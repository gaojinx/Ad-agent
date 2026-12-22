"""投流视频渲染：分镜 JSON → 渲染 → 校验（支持批量）。

流程：
1. 分镜校验（validate_storyboard）：检查字段、时长、画幅、素材路径与文案长度，
   统一补默认值并解析素材绝对路径；
2. 渲染（render_batch / render_single）：用 Pillow 合成每镜画面（背景图/视频 + 标题 +
   底部字幕），用 imageio-ffmpeg 自带的 ffmpeg 按镜编码 H.264/AAC 片段，concat 合并，
   可选混入 BGM，输出可投流的竖屏 MP4（默认 1080×1920@30fps）；
3. 成片校验（validate_video）：ffmpeg 探针 + 完整解码 + 抽帧黑屏检测 + 音量检测，
   逐项给出 checks / errors / warnings；
4. 批量：按 job 落盘 `config/video_render/output/<job_id>/manifest.json`，记录每条的
   渲染与校验结果，便于批量生成投流视频、重校验与下载。

安全约定：素材只能来自 `config/video_render/`（assets 或分镜同目录），
拒绝任何越界路径；输出文件名做白名单清洗；单次批量与时长有上限。
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat

from app.config import BASE_DIR

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
RENDER_ROOT = BASE_DIR / "config" / "video_render"
STORYBOARD_DIR = RENDER_ROOT / "storyboards"
ASSET_DIR = RENDER_ROOT / "assets"
OUTPUT_DIR = RENDER_ROOT / "output"

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30
MIN_SIDE = 180
MAX_SIDE = 2160
MIN_FPS = 15
MAX_FPS = 60
MIN_SCENE_DURATION = 0.4
MAX_SCENE_DURATION = 30.0
MAX_TOTAL_DURATION = 600.0
MAX_SCENES = 40
MAX_BATCH_ITEMS = 20
MAX_TITLE_CHARS = 120
MAX_SUBTITLE_CHARS = 160
MAX_NAME_CHARS = 60
DEFAULT_TOLERANCE = 0.45
PROBE_TIMEOUT_SEC = 30
RENDER_PRESET = "veryfast"
RENDER_CRF = "20"
MAX_VOICEOVER_CHARS = 220
MIN_PLAYBACK_SPEED = 0.5
MAX_PLAYBACK_SPEED = 2.0
MAX_TRIM_START = 600.0
SCRIPT_META_FIELDS = ("theme", "goal", "audience", "selling_points", "hook", "cta", "shooting_notes")
SCRIPT_SCENE_FIELDS = ("shot_type", "camera_move", "visual", "action", "material_hint")
SCRIPT_FIELD_LIMITS = {
    "theme": 60,
    "goal": 80,
    "audience": 80,
    "selling_points": 240,
    "hook": 100,
    "cta": 80,
    "shooting_notes": 300,
    "shot_type": 20,
    "camera_move": 20,
    "visual": 160,
    "action": 160,
    "material_hint": 120,
}
TTS_CACHE_DIR_NAME = "tts"
SUBTITLE_BOTTOM_MARGIN_RATIO = 0.17
# 品牌包：Logo 位置、水印与片尾约束
BRAND_LOGO_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
BRAND_LOGO_POSITION_LABELS = {
    "top-left": "左上角",
    "top-right": "右上角",
    "bottom-left": "左下角",
    "bottom-right": "右下角",
}
MAX_WATERMARK_CHARS = 40
MAX_DISCLAIMER_CHARS = 120
MIN_OUTRO_DURATION = 1.0
MAX_OUTRO_DURATION = 8.0
DEFAULT_OUTRO_DURATION = 2.5
# 多尺寸套件：常见信息流画幅 → 输出分辨率（最大边 1920 / 1080，偶数满足 yuv420p）
ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}
ASPECT_TAGS: dict[str, str] = {"9:16": "9x16", "4:5": "4x5", "1:1": "1x1", "16:9": "16x9"}
_TTS_STATUS_CACHE: dict[str, Any] | None = None

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}

JOB_ID_RE = re.compile(r"^vr_\d{8}_\d{6}_[0-9a-f]{4}$")
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_BG_TYPES = ("image", "video", "color")
_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
_FRAME_FRACTIONS = (0.1, 0.5, 0.9)
_CLOSING_PUNCT = "，。！？、；：）》】”’…,.!?;:)"
_VIDEO_RENDER_INTENT_RE = re.compile(
    r"(视频渲染|渲染视频|渲染成片|渲染分镜|视频成片|投流视频|分镜\s*(?:json|JSON|脚本|文件|数据)?|"
    r"渲染.{0,6}(?:视频|成片|分镜)|(?:生成|合成|渲染|批量).{0,8}(?:投流|广告|投放).{0,2}视频)"
)

_FONT_CANDIDATES_BOLD = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyhbd.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/Dengb.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
)
_FONT_CANDIDATES_REGULAR = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyh.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/Deng.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
)

_FFMPEG_LOCK = threading.Lock()
_FFMPEG_EXE: str | None = None
_FONT_CACHE: dict[tuple[str, int, bool], ImageFont.FreeTypeFont] = {}


class VideoRenderError(ValueError):
    """视频渲染失败，message 可直接展示给用户。"""


# ---------------------------------------------------------------- ffmpeg / 字体
def _ffmpeg_path() -> str:
    global _FFMPEG_EXE
    with _FFMPEG_LOCK:
        if _FFMPEG_EXE and Path(_FFMPEG_EXE).is_file():
            return _FFMPEG_EXE
    explicit = os.getenv("VIDEO_FFMPEG_BIN", "").strip()
    if explicit and Path(explicit).is_file():
        _FFMPEG_EXE = explicit
        return explicit
    try:
        import imageio_ffmpeg

        path = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise VideoRenderError(
            "服务端未安装视频处理组件（ffmpeg），请先安装 imageio-ffmpeg"
        ) from exc
    if not path or not Path(path).is_file():
        raise VideoRenderError("服务端未找到可用的 ffmpeg")
    _FFMPEG_EXE = path
    return path


def _run_ffmpeg(
    args: list[str], timeout: int, cwd: Path | None = None
) -> subprocess.CompletedProcess[bytes]:
    cmd = [_ffmpeg_path(), *args]
    kwargs: dict[str, Any] = {"capture_output": True, "timeout": timeout}
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise VideoRenderError(f"视频处理超时（超过 {timeout} 秒）") from exc
    except OSError as exc:
        raise VideoRenderError("视频处理组件启动失败") from exc


def ffmpeg_status() -> dict[str, Any]:
    try:
        path = _ffmpeg_path()
    except VideoRenderError as exc:
        return {"available": False, "path": "", "error": str(exc)}
    version = ""
    try:
        result = _run_ffmpeg(["-hide_banner", "-version"], timeout=10)
        first = (result.stdout or b"").decode("utf-8", errors="replace").splitlines()
        version = first[0].strip() if first else ""
    except VideoRenderError:
        version = ""
    return {"available": True, "path": path, "version": version, "error": ""}


def _font_path(bold: bool) -> str:
    explicit = os.getenv("VIDEO_RENDER_FONT", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    for item in (_FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REGULAR):
        if Path(item).is_file():
            return item
    for item in _FONT_CANDIDATES_REGULAR:
        if Path(item).is_file():
            return item
    return ""


def font_status() -> dict[str, Any]:
    regular = _font_path(False)
    bold = _font_path(True)
    return {"available": bool(regular or bold), "regular": regular, "bold": bold}


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    path = _font_path(bold)
    if not path:
        return ImageFont.load_default()
    key = (path, int(size), bool(bold))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        font = ImageFont.truetype(path, int(size))
    except OSError:
        return ImageFont.load_default()
    if len(_FONT_CACHE) > 64:
        _FONT_CACHE.clear()
    _FONT_CACHE[key] = font
    return font


# ---------------------------------------------------------------- TTS 配音
_OPENAI_TTS_VOICE_CATALOG: list[tuple[str, str]] = [
    ("alloy", "Alloy · 中性平衡"),
    ("ash", "Ash · 沉稳清晰"),
    ("ballad", "Ballad · 抒情柔和"),
    ("coral", "Coral · 亲和明亮"),
    ("echo", "Echo · 清朗男声"),
    ("fable", "Fable · 叙事感"),
    ("nova", "Nova · 青春活泼"),
    ("onyx", "Onyx · 低沉磁性"),
    ("sage", "Sage · 从容知性"),
    ("shimmer", "Shimmer · 清亮柔和"),
    ("verse", "Verse · 抑扬顿挫"),
]
_SAPI_KNOWN_LABELS: dict[str, tuple[str, str]] = {
    "microsoft huihui desktop": ("慧慧", "中文女声"),
    "microsoft huihui": ("慧慧", "中文女声"),
    "microsoft kangkang": ("康康", "中文男声"),
    "microsoft yaoyao": ("瑶瑶", "中文女声"),
    "microsoft zira desktop": ("Zira", "英文女声"),
}
_SAPI_VARIANTS: dict[str, list[dict[str, Any]]] = {
    "female": [
        {"key": "standard", "label": "标准女声", "pitch": 0.0, "tempo": 1.0, "style": "标准", "desc": "系统原声，通用口播"},
        {"key": "bright", "label": "清亮女声", "pitch": 2.5, "tempo": 1.0, "style": "清亮", "desc": "音调更亮，适合美妆 / 日用品"},
        {"key": "lively", "label": "活泼女声", "pitch": 4.0, "tempo": 1.08, "style": "活泼", "desc": "更快更跳，适合促销 / 种草"},
        {"key": "gentle", "label": "温柔女声", "pitch": -2.0, "tempo": 0.96, "style": "温柔", "desc": "语速稍慢，适合护肤 / 母婴"},
        {"key": "deep", "label": "磁性女声", "pitch": -4.0, "tempo": 0.94, "style": "磁性", "desc": "低沉有质感，适合品牌口播"},
    ],
    "male": [
        {"key": "standard", "label": "标准男声", "pitch": 0.0, "tempo": 1.0, "style": "标准", "desc": "系统原声，通用口播"},
        {"key": "clear", "label": "清朗男声", "pitch": 2.0, "tempo": 1.0, "style": "清朗", "desc": "音调更亮，适合科技 / 测评"},
        {"key": "lively", "label": "活力男声", "pitch": 3.5, "tempo": 1.08, "style": "活力", "desc": "更快更有冲击力，适合促销"},
        {"key": "steady", "label": "沉稳男声", "pitch": -2.5, "tempo": 0.95, "style": "沉稳", "desc": "语速稳健，适合口播讲解"},
        {"key": "magnetic", "label": "磁性男声", "pitch": -4.0, "tempo": 0.92, "style": "磁性", "desc": "低沉磁性，适合品牌 / 高端线"},
    ],
    "neutral": [
        {"key": "standard", "label": "标准原声", "pitch": 0.0, "tempo": 1.0, "style": "标准", "desc": "系统原声，通用口播"},
        {"key": "bright", "label": "清亮原声", "pitch": 2.5, "tempo": 1.0, "style": "清亮", "desc": "音调更亮，适合轻快内容"},
        {"key": "lively", "label": "活泼原声", "pitch": 4.0, "tempo": 1.08, "style": "活泼", "desc": "更快更跳，适合促销内容"},
        {"key": "gentle", "label": "温柔原声", "pitch": -2.0, "tempo": 0.96, "style": "温柔", "desc": "语速稍慢，适合舒缓内容"},
        {"key": "deep", "label": "磁性原声", "pitch": -4.0, "tempo": 0.94, "style": "磁性", "desc": "低沉有质感，适合品牌口播"},
    ],
}


def _tts_api_config() -> dict[str, str]:
    base = os.getenv("VIDEO_TTS_API_BASE", "").strip().rstrip("/")
    return {
        "base": base,
        "key": os.getenv("VIDEO_TTS_API_KEY", "").strip(),
        "model": os.getenv("VIDEO_TTS_MODEL", "tts-1").strip() or "tts-1",
        "voice": os.getenv("VIDEO_TTS_VOICE", "alloy").strip() or "alloy",
    }


def _sapi_shell() -> str:
    """优先使用 PowerShell 7（可枚举并合成 OneCore 音色），否则回退 Windows PowerShell。"""
    if shutil.which("pwsh"):
        return "pwsh"
    return "powershell"


def _query_sapi_voices() -> list[dict[str, str]]:
    """查询 Windows SAPI 可用基础音色（仅 Windows 且系统有 System.Speech 时可用）。"""
    if os.name != "nt":
        return []
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.GetInstalledVoices() | ForEach-Object { "
        "$i = $_.VoiceInfo; Write-Output ($i.Name + '|' + $i.Culture + '|' + $i.Gender) }; "
        "$s.Dispose()"
    )
    try:
        result = subprocess.run(
            [_sapi_shell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    voices: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in (result.stdout or b"").decode("utf-8", errors="replace").splitlines():
        parts = line.strip().split("|")
        if len(parts) >= 2 and parts[0].strip():
            name = parts[0].strip()
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            voices.append(
                {
                    "name": name,
                    "culture": parts[1].strip() or "",
                    "gender": parts[2].strip() if len(parts) > 2 else "",
                }
            )
    return voices


def _voice_gender_key(gender: str) -> str:
    value = str(gender or "").strip().lower()
    if "female" in value:
        return "female"
    if "male" in value:
        return "male"
    return "neutral"


def _sapi_voice_profiles() -> list[dict[str, Any]]:
    """把系统基础音色扩展为可直接选择的音色库（每个基础音色带 5 种风格变体）。"""
    base_voices = _query_sapi_voices()
    if not base_voices:
        return []
    zh_voices = [v for v in base_voices if v["culture"].lower().startswith("zh")]
    effective = zh_voices or base_voices
    has_desktop_huihui = any(v["name"].lower() == "microsoft huihui desktop" for v in effective)
    seen_base: set[str] = set()
    profiles: list[dict[str, Any]] = []
    for voice in effective:
        key = voice["name"].lower()
        if key in seen_base:
            continue
        # OneCore 的 Microsoft Huihui 与 Microsoft Huihui Desktop 合成结果相同，保留 Desktop 避免重复
        if key == "microsoft huihui" and has_desktop_huihui:
            continue
        seen_base.add(key)
        known = _SAPI_KNOWN_LABELS.get(key)
        base_label = known[0] if known else voice["name"].replace("Microsoft ", "").replace(" Desktop", "")
        base_kind = known[1] if known else ("中文语音" if voice["culture"].lower().startswith("zh") else voice["culture"] or "系统语音")
        group_label = f"{base_label} · {base_kind}"
        variants = _SAPI_VARIANTS[_voice_gender_key(voice["gender"])]
        for variant in variants:
            is_standard = variant["key"] == "standard"
            voice_id = voice["name"] if is_standard else f"{voice['name']}@{variant['key']}"
            profiles.append(
                {
                    "id": voice_id,
                    "name": voice["name"],
                    "label": f"{base_label} · {variant['label']}",
                    "culture": voice["culture"],
                    "gender": voice["gender"],
                    "style": variant["style"],
                    "desc": variant["desc"],
                    "base_voice": voice["name"],
                    "base_label": base_label,
                    "group_label": group_label,
                    "variant": variant["key"],
                    "pitch": variant["pitch"],
                    "tempo": variant["tempo"],
                }
            )
    return profiles


def _resolve_voice_selection(voice: str) -> dict[str, Any]:
    """解析音色值：支持系统音色名与 `基础音色@风格` 变体 id。"""
    raw = str(voice or "").strip()
    base_name, variant_key = raw, "standard"
    if "@" in raw:
        left, right = raw.rsplit("@", 1)
        if left.strip():
            base_name, variant_key = left.strip(), right.strip() or "standard"
    if not base_name:
        return {"base_voice": "", "variant": "standard", "pitch": 0.0, "tempo": 1.0}
    variant = next(
        (item for item in _SAPI_VARIANTS["female"] + _SAPI_VARIANTS["male"] + _SAPI_VARIANTS["neutral"]
         if item["key"] == variant_key),
        None,
    )
    if variant is None:
        # 未识别的 @ 后缀按完整名称处理，交给系统 SelectVoice 校验并给出明确报错
        return {"base_voice": raw, "variant": "standard", "pitch": 0.0, "tempo": 1.0}
    return {
        "base_voice": base_name,
        "variant": variant_key,
        "pitch": float(variant["pitch"]),
        "tempo": float(variant["tempo"]),
    }


def _openai_voice_profiles(api: dict[str, str]) -> list[dict[str, Any]]:
    catalog = dict(_OPENAI_TTS_VOICE_CATALOG)
    ordered: list[tuple[str, str]] = []
    configured = api["voice"]
    if configured:
        ordered.append((configured, catalog.get(configured, f"{configured} · 自定义音色")))
    for name, label in _OPENAI_TTS_VOICE_CATALOG:
        if name != configured:
            ordered.append((name, label))
    return [
        {
            "id": name,
            "name": name,
            "label": label,
            "culture": "API",
            "gender": "",
            "style": "API 音色",
            "desc": "OpenAI 兼容 /audio/speech 音色",
            "base_voice": name,
            "base_label": label.split(" · ")[0],
            "group_label": "在线语音接口音色",
            "variant": "standard",
            "pitch": 0.0,
            "tempo": 1.0,
        }
        for name, label in ordered
    ]


def tts_status(force: bool = False) -> dict[str, Any]:
    """TTS 配音能力状态：优先 OpenAI 兼容 /audio/speech，其次 Windows SAPI 本地音色库。"""
    global _TTS_STATUS_CACHE
    if _TTS_STATUS_CACHE is not None and not force:
        return copy.deepcopy(_TTS_STATUS_CACHE)
    api = _tts_api_config()
    if api["base"]:
        voices = _openai_voice_profiles(api)
        result: dict[str, Any] = {
            "available": True,
            "provider": "openai_compatible",
            "provider_label": "OpenAI 兼容语音接口",
            "voices": voices,
            "default_voice": api["voice"],
            "model": api["model"],
            "error": "",
        }
    else:
        profiles = _sapi_voice_profiles()
        default_profile = next((item for item in profiles if item.get("variant") == "standard"), None)
        default_voice = str(default_profile.get("id") or "") if default_profile else ""
        result = {
            "available": bool(profiles),
            "provider": "windows_sapi" if profiles else "",
            "provider_label": "Windows 本地语音" if profiles else "",
            "voices": profiles,
            "default_voice": default_voice,
            "model": "",
            "error": "" if profiles else "未检测到可用 TTS：请配置 VIDEO_TTS_API_BASE 或使用带中文语音的 Windows 环境",
        }
    _TTS_STATUS_CACHE = result
    return copy.deepcopy(result)


def _synthesize_openai_speech(text: str, voice: str, out_path: Path, api: dict[str, str]) -> None:
    import httpx

    headers = {"Content-Type": "application/json"}
    if api["key"]:
        headers["Authorization"] = f"Bearer {api['key']}"
    payload = {
        "model": api["model"],
        "input": text,
        "voice": voice or api["voice"],
        "response_format": "wav",
    }
    try:
        response = httpx.post(
            f"{api['base']}/audio/speech", json=payload, headers=headers, timeout=90
        )
    except httpx.HTTPError as exc:
        raise VideoRenderError(f"语音合成请求失败：{exc}") from exc
    if response.status_code != 200 or not response.content:
        detail = response.text[:200] if response.text else f"HTTP {response.status_code}"
        raise VideoRenderError(f"语音合成接口返回异常：{detail}")
    out_path.write_bytes(response.content)


def _apply_voice_style(raw_path: Path, out_path: Path, pitch: float, tempo: float) -> None:
    """用 ffmpeg 对原始语音做音高/语速风格变体，保持时长接近原语音。"""
    if abs(pitch) < 0.01 and abs(tempo - 1.0) < 0.005:
        raw_path.replace(out_path)
        return
    factor = 2 ** (float(pitch) / 12.0)
    atempo = max(0.5, min(2.0, float(tempo) / factor))
    filters = (
        f"aresample=44100,asetrate={44100 * factor:.2f},"
        f"aresample=44100,atempo={atempo:.5f}"
    )
    result = _run_ffmpeg(
        [
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(raw_path),
            "-filter:a",
            filters,
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ],
        timeout=60,
    )
    if result.returncode != 0 or not out_path.is_file() or out_path.stat().st_size <= 100:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise VideoRenderError(f"语音风格处理失败：{detail[-200:] or '未生成音频文件'}")


def _synthesize_sapi(text: str, voice: str, rate: int, out_path: Path) -> None:
    if os.name != "nt":
        raise VideoRenderError("当前系统不支持本地 TTS，请配置 VIDEO_TTS_API_BASE 使用在线语音接口")
    selection = _resolve_voice_selection(voice)
    base_voice = str(selection.get("base_voice") or "")
    shell = _sapi_shell()
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "if ($env:VR_TTS_VOICE) { "
        "try { $s.SelectVoice($env:VR_TTS_VOICE) } "
        "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 2 } }; "
        "$s.Rate = [int]$env:VR_TTS_RATE; "
        "$s.SetOutputToWaveFile($env:VR_TTS_OUT); "
        "$s.Speak([System.IO.File]::ReadAllText($env:VR_TTS_TEXT, [System.Text.Encoding]::UTF8)); "
        "$s.Dispose()"
    )
    token = uuid.uuid4().hex[:8]
    text_file = out_path.with_name(f".{out_path.stem}.{token}.txt")
    raw_path = out_path.with_name(f".{out_path.stem}.{token}.raw.wav")
    text_file.write_text(text, encoding="utf-8")
    env = dict(
        os.environ,
        VR_TTS_VOICE=base_voice,
        VR_TTS_RATE=str(max(-10, min(10, int(rate)))),
        VR_TTS_OUT=str(raw_path),
        VR_TTS_TEXT=str(text_file),
    )
    try:
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            timeout=90,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 2:
            raise VideoRenderError(f"本地音色不可用：{base_voice or voice}")
        if result.returncode != 0 or not raw_path.is_file() or raw_path.stat().st_size <= 100:
            stderr = (result.stderr or b"").decode("gbk", errors="replace").strip()
            raise VideoRenderError(f"本地语音合成失败：{stderr[-200:] or '未生成音频文件'}")
        _apply_voice_style(
            raw_path,
            out_path,
            float(selection.get("pitch") or 0.0),
            float(selection.get("tempo") or 1.0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VideoRenderError("本地语音合成失败或超时") from exc
    finally:
        text_file.unlink(missing_ok=True)
        raw_path.unlink(missing_ok=True)


def synthesize_speech(text: str, voice: str = "", rate: int = 0, out_path: Path | str = "") -> Path:
    """把口播文案合成为 WAV 音频（带缓存），返回音频路径。"""
    content = str(text or "").strip()
    if not content:
        raise VideoRenderError("口播文案不能为空")
    status = tts_status()
    if not status["available"]:
        raise VideoRenderError(status.get("error") or "未检测到可用 TTS")
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    selected_voice = voice or status.get("default_voice") or ""
    api = _tts_api_config()
    if api["base"]:
        _synthesize_openai_speech(content, selected_voice, target, api)
    else:
        _synthesize_sapi(content, selected_voice, rate, target)
    if not target.is_file() or target.stat().st_size <= 100:
        raise VideoRenderError("语音合成未生成有效音频")
    return target


def voiceover_audio_path(text: str, voice: str = "", rate: int = 0) -> Path:
    """按文案/音色/语速缓存口播音频，避免重复合成。"""
    status = tts_status()
    provider = status.get("provider") or "none"
    selected_voice = voice or status.get("default_voice") or ""
    digest = hashlib.sha1(
        f"{provider}|{selected_voice}|{int(rate)}|{text}".encode("utf-8")
    ).hexdigest()[:20]
    cache_dir = ASSET_DIR / TTS_CACHE_DIR_NAME
    target = cache_dir / f"vo_{digest}.wav"
    if target.is_file() and target.stat().st_size > 100:
        return target
    return synthesize_speech(text, selected_voice, rate, target)


def _probe_audio_duration(path: Path | str) -> float:
    file_path = Path(path)
    try:
        with wave.open(str(file_path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or 1
            return round(frames / float(rate), 3)
    except Exception:  # noqa: BLE001 - 非 WAV 或损坏时回退 ffmpeg
        pass
    try:
        result = _run_ffmpeg(["-hide_banner", "-i", str(file_path), "-f", "null", "-"], timeout=30)
    except VideoRenderError:
        return 0.0
    text = (result.stderr or b"").decode("utf-8", errors="replace")
    match = re.search(r"Duration:\s*(\d+):(\d+):([0-9.]+)", text)
    if not match:
        return 0.0
    return round(int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3)), 3)


def prepare_voiceover(spec: dict[str, Any]) -> dict[str, Any]:
    """渲染前把每镜 voiceover 文案合成为音频，并按语音长度自动延长镜头时长。"""
    if not any(scene.get("voiceover") for scene in spec.get("scenes") or []):
        return spec
    if not tts_status()["available"]:
        raise VideoRenderError(
            "分镜配置了口播文案（voiceover），但当前没有可用 TTS："
            "请配置 VIDEO_TTS_API_BASE 或使用带中文语音的 Windows 环境"
        )
    updated = copy.deepcopy(spec)
    tts = updated.get("tts") or {}
    rate = int(tts.get("rate") or 0)
    global_voice = str(tts.get("voice") or "")
    total = 0.0
    for index, scene in enumerate(updated.get("scenes") or []):
        text = str(scene.get("voiceover") or "").strip()
        if text and not scene.get("audio_path"):
            try:
                audio_path = voiceover_audio_path(text, scene.get("voice") or global_voice, rate)
            except VideoRenderError as exc:
                raise VideoRenderError(f"第 {index + 1} 镜配音失败：{exc}") from exc
            speech_duration = _probe_audio_duration(audio_path)
            scene["audio_path"] = str(audio_path)
            scene["voiceover_audio_duration"] = speech_duration
            current = float(scene.get("duration") or 0)
            if speech_duration > 0 and speech_duration + 0.25 > current:
                scene["duration"] = round(min(MAX_SCENE_DURATION, speech_duration + 0.35), 3)
        total += float(scene.get("duration") or 0)
    updated["total_duration"] = round(total, 3)
    return updated


# ---------------------------------------------------------------- 分镜校验
def _within_roots(path: Path, roots: tuple[Path, ...]) -> bool:
    for root in roots:
        if path == root or root in path.parents:
            return True
    return False


def _allowed_roots(allowed_roots: Any = None) -> tuple[Path, ...]:
    raw = allowed_roots if allowed_roots is not None else (RENDER_ROOT,)
    if isinstance(raw, (str, Path)):
        raw = (raw,)
    roots: list[Path] = []
    for item in raw:
        try:
            roots.append(Path(item).resolve())
        except OSError:
            continue
    return tuple(roots)


def _base_dirs(base_dir: Any, roots: tuple[Path, ...]) -> list[Path]:
    dirs: list[Path] = []
    for item in (base_dir, ASSET_DIR, RENDER_ROOT):
        if not item:
            continue
        try:
            resolved = Path(item).resolve()
        except OSError:
            continue
        if resolved.is_dir() and _within_roots(resolved, roots) and resolved not in dirs:
            dirs.append(resolved)
    return dirs


def _resolve_asset(
    raw: Any,
    base_dirs: list[Path],
    roots: tuple[Path, ...],
    extensions: set[str],
    label: str,
) -> tuple[Path | None, str]:
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        return None, f"{label}路径不能为空"
    candidate = Path(text)
    candidates = [candidate] if candidate.is_absolute() else [d / candidate for d in base_dirs]
    seen: set[Path] = set()
    for item in candidates:
        try:
            resolved = item.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if not resolved.is_file():
            continue
        if not _within_roots(resolved, roots):
            return None, f"{label}路径超出允许目录（仅允许 config/video_render 内素材）"
        if resolved.suffix.lower() not in extensions:
            allowed = "/".join(sorted(ext.lstrip(".") for ext in extensions))
            return None, f"{label}格式不支持（仅支持 {allowed}）：{text}"
        return resolved, ""
    return None, f"{label}不存在：{text}（请放到 config/video_render/assets/ 或分镜同目录）"


def _parse_color(value: Any) -> tuple[int, int, int] | None:
    text = str(value or "").strip()
    match = _HEX_COLOR_RE.match(text)
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return tuple(int(digits[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _safe_filename(name: str, fallback: str = "video") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip(" ._")
    if not cleaned:
        cleaned = fallback
    return cleaned[:48]


def _public_scene(scene: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "id": scene["id"],
        "duration": scene["duration"],
        "background": scene["background"],
        "title": scene["title"],
        "subtitle": scene["subtitle"],
        "transition": scene["transition"],
        "has_audio": bool(scene.get("audio_path")),
        "voiceover": scene.get("voiceover") or "",
        "voice": scene.get("voice") or "",
        "trim_start": scene.get("trim_start", 0.0),
        "speed": scene.get("speed", 1.0),
        "source_volume": scene.get("source_volume", 0.0),
    }
    for key in SCRIPT_SCENE_FIELDS:
        if scene.get(key):
            payload[key] = scene[key]
    if scene.get("generated_outro"):
        payload["generated_outro"] = True
    return payload


def _public_brand(brand: Any) -> dict[str, Any] | None:
    if not isinstance(brand, dict):
        return None
    outro = brand.get("outro") if isinstance(brand.get("outro"), dict) else {}
    return {
        "preset_id": brand.get("preset_id") or "",
        "has_logo": bool(brand.get("logo_path")),
        "logo_position": brand.get("logo_position") or "top-left",
        "logo_scale": brand.get("logo_scale", 0.12),
        "logo_opacity": brand.get("logo_opacity", 1.0),
        "watermark_text": brand.get("watermark_text") or "",
        "watermark_opacity": brand.get("watermark_opacity", 0.22),
        "brand_color": brand.get("brand_color") or "#2563EB",
        "disclaimer": brand.get("disclaimer") or "",
        "outro": {
            "title": outro.get("title") or "",
            "subtitle": outro.get("subtitle") or "",
            "voiceover": outro.get("voiceover") or "",
            "duration": outro.get("duration", DEFAULT_OUTRO_DURATION),
        },
    }


def _public_storyboard(spec: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "version": spec["version"],
        "name": spec["name"],
        "width": spec["width"],
        "height": spec["height"],
        "fps": spec["fps"],
        "total_duration": spec["total_duration"],
        "has_bgm": bool(spec.get("bgm")),
        "has_voiceover": any(scene.get("voiceover") for scene in spec["scenes"]),
        "tts": spec.get("tts") or {},
        "scenes": [_public_scene(scene) for scene in spec["scenes"]],
    }
    brand = _public_brand(spec.get("brand"))
    if brand is not None:
        payload["brand"] = brand
    if spec.get("script"):
        payload["script"] = copy.deepcopy(spec["script"])
    return payload


def _source_storyboard(spec: dict[str, Any]) -> dict[str, Any]:
    """还原可再次提交渲染的分镜结构（素材用绝对路径，仅写入内部 sidecar 供素材分析复用）。"""
    scenes: list[dict[str, Any]] = []
    for scene in spec["scenes"]:
        if scene.get("generated_outro"):
            continue
        entry: dict[str, Any] = {
            "id": scene["id"],
            "duration": scene["duration"],
            "title": scene.get("title") or "",
            "subtitle": scene.get("subtitle") or "",
            "transition": scene.get("transition") or "none",
        }
        if scene.get("voiceover"):
            entry["voiceover"] = scene["voiceover"]
        if scene.get("voice"):
            entry["voice"] = scene["voice"]
        if scene["background"] == "image" and scene.get("image_path"):
            entry["image"] = scene["image_path"]
        elif scene["background"] == "video" and scene.get("video_path"):
            entry["video"] = scene["video_path"]
        else:
            entry["color"] = scene.get("color") or "#101828"
        if scene.get("audio_path"):
            entry["audio"] = scene["audio_path"]
        if scene.get("trim_start"):
            entry["trim_start"] = scene["trim_start"]
        if scene.get("speed") not in (None, 1, 1.0):
            entry["speed"] = scene["speed"]
        if scene.get("source_volume"):
            entry["source_volume"] = scene["source_volume"]
        for key in SCRIPT_SCENE_FIELDS:
            if scene.get(key):
                entry[key] = scene[key]
        scenes.append(entry)
    result: dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "name": spec["name"],
        "width": spec["width"],
        "height": spec["height"],
        "fps": spec["fps"],
        "scenes": scenes,
    }
    if spec.get("script"):
        result["script"] = copy.deepcopy(spec["script"])
    bgm = spec.get("bgm")
    if isinstance(bgm, dict) and bgm.get("bgm_path"):
        result["bgm"] = {"path": bgm["bgm_path"], "volume": bgm.get("volume", 0.25)}
    if spec.get("tts"):
        result["tts"] = spec["tts"]
    brand = spec.get("brand")
    if isinstance(brand, dict):
        outro = brand.get("outro") if isinstance(brand.get("outro"), dict) else {}
        source_brand: dict[str, Any] = {
            "preset_id": brand.get("preset_id") or "",
            "logo": brand.get("logo_path") or "",
            "logo_position": brand.get("logo_position") or "top-left",
            "logo_scale": brand.get("logo_scale", 0.12),
            "logo_opacity": brand.get("logo_opacity", 1.0),
            "watermark_text": brand.get("watermark_text") or "",
            "watermark_opacity": brand.get("watermark_opacity", 0.22),
            "brand_color": brand.get("brand_color") or "#2563EB",
            "disclaimer": brand.get("disclaimer") or "",
            "outro": {
                "title": outro.get("title") or "",
                "subtitle": outro.get("subtitle") or "",
                "voiceover": outro.get("voiceover") or "",
                "duration": outro.get("duration", DEFAULT_OUTRO_DURATION),
            },
        }
        result["brand"] = source_brand
    return result


def validate_storyboard(
    storyboard: Any,
    *,
    base_dir: Any = None,
    allowed_roots: Any = None,
) -> dict[str, Any]:
    """校验并规范化分镜 JSON，返回 {ok, errors, warnings, storyboard}。

    storyboard 为规范化结果（素材路径已解析为绝对路径），校验失败时为 None。
    """
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(storyboard, dict):
        return {"ok": False, "errors": ["分镜必须是 JSON 对象（dict）"], "warnings": [], "storyboard": None}

    roots = _allowed_roots(allowed_roots)
    bases = _base_dirs(base_dir, roots)

    version = storyboard.get("version", SCHEMA_VERSION)
    if version not in (None, "", SCHEMA_VERSION):
        errors.append(f"version 仅支持 {SCHEMA_VERSION}，收到 {version!r}")

    raw_name = str(storyboard.get("name") or "").strip()
    name = raw_name[:MAX_NAME_CHARS] if raw_name else "video"

    def _int_field(key: str, default: int, lo: int, hi: int, even: bool = False) -> int:
        value = storyboard.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{key} 必须是整数")
            return default
        number = int(value)
        if number != value:
            errors.append(f"{key} 必须是整数")
            return default
        if number < lo or number > hi:
            errors.append(f"{key} 必须在 {lo}~{hi} 之间，当前 {number}")
            return default
        if even and number % 2 != 0:
            errors.append(f"{key} 必须是偶数（视频编码 yuv420p 要求），当前 {number}")
            return default
        return number

    width = _int_field("width", DEFAULT_WIDTH, MIN_SIDE, MAX_SIDE, even=True)
    height = _int_field("height", DEFAULT_HEIGHT, MIN_SIDE, MAX_SIDE, even=True)
    fps = _int_field("fps", DEFAULT_FPS, MIN_FPS, MAX_FPS)

    bgm_spec: dict[str, Any] | None = None
    raw_bgm = storyboard.get("bgm")
    if raw_bgm not in (None, "", {}):
        if not isinstance(raw_bgm, dict):
            errors.append("bgm 必须是对象：{path, volume}")
        else:
            bgm_path, bgm_err = _resolve_asset(
                raw_bgm.get("path"), bases, roots, AUDIO_EXTENSIONS, "BGM "
            )
            if bgm_err:
                errors.append(bgm_err)
            volume_raw = raw_bgm.get("volume", 0.25)
            try:
                volume = float(volume_raw)
            except (TypeError, ValueError):
                volume = 0.25
                warnings.append("bgm.volume 不是数字，已按 0.25 处理")
            if volume < 0 or volume > 1:
                volume = max(0.0, min(1.0, volume))
                warnings.append(f"bgm.volume 超出 0~1，已收敛为 {volume:.2f}")
            if bgm_path is not None:
                bgm_spec = {"path": str(raw_bgm.get("path")), "volume": round(volume, 3), "bgm_path": str(bgm_path)}

    tts_spec: dict[str, Any] = {}
    raw_tts = storyboard.get("tts")
    if isinstance(raw_tts, dict):
        voice = str(raw_tts.get("voice") or "").strip()[:60]
        rate_raw = raw_tts.get("rate", 0)
        try:
            rate = int(rate_raw)
        except (TypeError, ValueError):
            rate = 0
        if rate < -10 or rate > 10:
            warnings.append(f"tts.rate 超出 -10~10，已收敛为 {max(-10, min(10, rate))}")
            rate = max(-10, min(10, rate))
        tts_spec = {"voice": voice, "rate": rate}
    elif raw_tts not in (None, ""):
        warnings.append("tts 必须是对象：{voice, rate}，已忽略")

    script_meta: dict[str, str] = {}
    raw_script = storyboard.get("script")
    if isinstance(raw_script, dict):
        for key in SCRIPT_META_FIELDS:
            value = str(raw_script.get(key) or "").strip()
            if value:
                script_meta[key] = value[: SCRIPT_FIELD_LIMITS[key]]
    elif raw_script not in (None, ""):
        warnings.append("script 必须是拍摄脚本对象，已忽略")

    def _float_field(raw_value: Any, default: float, lo: float, hi: float, label: str) -> float:
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            warnings.append(f"{label} 不是数字，已按 {default:g} 处理")
            return default
        if value < lo or value > hi:
            value = max(lo, min(hi, value))
            warnings.append(f"{label} 超出 {lo:g}~{hi:g}，已收敛为 {value:g}")
        return round(value, 4)

    # 品牌包：Logo / 水印 / 主色 / 免责声明 / 片尾
    brand_spec: dict[str, Any] | None = None
    raw_brand = storyboard.get("brand")
    if raw_brand not in (None, "", {}):
        if not isinstance(raw_brand, dict):
            errors.append("brand 必须是对象：{logo, logo_position, brand_color, watermark_text, disclaimer, outro}")
        else:
            raw_color = raw_brand.get("brand_color")
            if raw_color in (None, ""):
                brand_color = "#2563EB"
                brand_color_rgb = (37, 99, 235)
            else:
                parsed = _parse_color(raw_color)
                if parsed is None:
                    errors.append(f"brand.brand_color 需为 #RRGGBB 或 #RGB，当前 {raw_color!r}")
                    brand_color = "#2563EB"
                    brand_color_rgb = (37, 99, 235)
                else:
                    brand_color_rgb = parsed
                    brand_color = "#%02X%02X%02X" % parsed

            logo_raw = str(raw_brand.get("logo") or "").strip()[:200]
            logo_path = ""
            if logo_raw:
                path, err = _resolve_asset(logo_raw, bases, roots, IMAGE_EXTENSIONS, "品牌 Logo")
                if err:
                    errors.append(err)
                else:
                    logo_path = str(path)

            logo_position = str(raw_brand.get("logo_position") or "top-left").strip().lower()
            if logo_position not in BRAND_LOGO_POSITIONS:
                warnings.append(f"brand.logo_position={logo_position!r} 不支持，已按 top-left 处理")
                logo_position = "top-left"
            logo_scale = _float_field(
                raw_brand.get("logo_scale", 0.12), 0.12, 0.04, 0.3, "brand.logo_scale"
            )
            logo_opacity = _float_field(
                raw_brand.get("logo_opacity", 1.0), 1.0, 0.1, 1.0, "brand.logo_opacity"
            )

            watermark_text = str(raw_brand.get("watermark_text") or "").strip()
            if len(watermark_text) > MAX_WATERMARK_CHARS:
                warnings.append(f"brand.watermark_text 超过 {MAX_WATERMARK_CHARS} 字，已截断")
                watermark_text = watermark_text[:MAX_WATERMARK_CHARS]
            watermark_opacity = _float_field(
                raw_brand.get("watermark_opacity", 0.22),
                0.22,
                0.05,
                0.6,
                "brand.watermark_opacity",
            )

            disclaimer = str(raw_brand.get("disclaimer") or "").strip()
            if len(disclaimer) > MAX_DISCLAIMER_CHARS:
                warnings.append(f"brand.disclaimer 超过 {MAX_DISCLAIMER_CHARS} 字，已截断")
                disclaimer = disclaimer[:MAX_DISCLAIMER_CHARS]

            outro: dict[str, Any] = {
                "title": "",
                "subtitle": "",
                "voiceover": "",
                "duration": DEFAULT_OUTRO_DURATION,
                "color": brand_color,
                "color_rgb": brand_color_rgb,
            }
            raw_outro = raw_brand.get("outro")
            if raw_outro not in (None, "", {}):
                if not isinstance(raw_outro, dict):
                    errors.append("brand.outro 必须是对象：{title, subtitle, voiceover, duration}")
                else:
                    outro_title = str(raw_outro.get("title") or "").strip()
                    if len(outro_title) > MAX_TITLE_CHARS:
                        warnings.append(f"brand.outro.title 超过 {MAX_TITLE_CHARS} 字，已截断")
                        outro_title = outro_title[:MAX_TITLE_CHARS]
                    outro_subtitle = str(raw_outro.get("subtitle") or "").strip()
                    if len(outro_subtitle) > MAX_SUBTITLE_CHARS:
                        warnings.append(f"brand.outro.subtitle 超过 {MAX_SUBTITLE_CHARS} 字，已截断")
                        outro_subtitle = outro_subtitle[:MAX_SUBTITLE_CHARS]
                    outro_voiceover = str(raw_outro.get("voiceover") or "").strip()
                    if len(outro_voiceover) > MAX_VOICEOVER_CHARS:
                        warnings.append(f"brand.outro.voiceover 超过 {MAX_VOICEOVER_CHARS} 字，已截断")
                        outro_voiceover = outro_voiceover[:MAX_VOICEOVER_CHARS]
                    outro_duration = _float_field(
                        raw_outro.get("duration", DEFAULT_OUTRO_DURATION),
                        DEFAULT_OUTRO_DURATION,
                        MIN_OUTRO_DURATION,
                        MAX_OUTRO_DURATION,
                        "brand.outro.duration",
                    )
                    outro["title"] = outro_title
                    outro["subtitle"] = outro_subtitle
                    outro["voiceover"] = outro_voiceover
                    outro["duration"] = outro_duration

            has_outro = bool(outro["title"] or outro["subtitle"] or outro["voiceover"])
            brand_meaningful = bool(
                logo_raw
                or watermark_text
                or disclaimer
                or has_outro
                or raw_brand.get("preset_id")
                or raw_brand.get("brand_color") not in (None, "")
            )
            if brand_meaningful:
                brand_spec = {
                    "preset_id": str(raw_brand.get("preset_id") or "").strip()[:40],
                    "logo": logo_raw,
                    "logo_path": logo_path,
                    "logo_position": logo_position,
                    "logo_scale": logo_scale,
                    "logo_opacity": logo_opacity,
                    "watermark_text": watermark_text,
                    "watermark_opacity": watermark_opacity,
                    "brand_color": brand_color,
                    "brand_color_rgb": brand_color_rgb,
                    "disclaimer": disclaimer,
                    "outro": outro,
                }

    raw_scenes = storyboard.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        errors.append("scenes 必须是非空数组，至少包含 1 个分镜")
        raw_scenes = []
    if len(raw_scenes) > MAX_SCENES:
        errors.append(f"scenes 最多 {MAX_SCENES} 个，当前 {len(raw_scenes)} 个")

    scenes: list[dict[str, Any]] = []
    total_duration = 0.0
    has_text = False
    has_audio = False
    has_voiceover = False
    for index, raw_scene in enumerate(raw_scenes[:MAX_SCENES]):
        prefix = f"scenes[{index}]"
        if not isinstance(raw_scene, dict):
            errors.append(f"{prefix} 必须是对象")
            continue
        scene_id = str(raw_scene.get("id") or f"s{index + 1}").strip()[:24] or f"s{index + 1}"

        duration_raw = raw_scene.get("duration")
        if isinstance(duration_raw, bool) or not isinstance(duration_raw, (int, float)):
            errors.append(f"{prefix}.duration 必填且必须是数字（秒）")
            duration = 0.0
        else:
            duration = round(float(duration_raw), 3)
            if duration < MIN_SCENE_DURATION or duration > MAX_SCENE_DURATION:
                errors.append(
                    f"{prefix}.duration 必须在 {MIN_SCENE_DURATION}~{MAX_SCENE_DURATION} 秒之间，当前 {duration}"
                )
        total_duration += max(duration, 0.0)

        provided = [
            key
            for key in _BG_TYPES
            if raw_scene.get(key) not in (None, "")
        ]
        if not provided:
            errors.append(f"{prefix} 必须提供 image / video / color 之一作为背景")
            background = "color"
            color_rgb = (16, 24, 40)
            resolved_bg = ""
        elif len(provided) > 1:
            errors.append(f"{prefix} 的 image / video / color 只能提供一个，当前同时给了 {', '.join(provided)}")
            background = provided[0]
            color_rgb = (16, 24, 40)
            resolved_bg = ""
        else:
            background = provided[0]
            color_rgb = (16, 24, 40)
            resolved_bg = ""
            if background == "color":
                parsed = _parse_color(raw_scene.get("color"))
                if parsed is None:
                    errors.append(f"{prefix}.color 需为 #RRGGBB 或 #RGB，当前 {raw_scene.get('color')!r}")
                else:
                    color_rgb = parsed
            elif background == "image":
                path, err = _resolve_asset(raw_scene.get("image"), bases, roots, IMAGE_EXTENSIONS, "背景图片")
                if err:
                    errors.append(f"{prefix}: {err}")
                else:
                    resolved_bg = str(path)
            else:
                path, err = _resolve_asset(raw_scene.get("video"), bases, roots, VIDEO_EXTENSIONS, "背景视频")
                if err:
                    errors.append(f"{prefix}: {err}")
                else:
                    resolved_bg = str(path)

        title = str(raw_scene.get("title") or raw_scene.get("text") or "").strip()
        if len(title) > MAX_TITLE_CHARS:
            warnings.append(f"{prefix}.title 超过 {MAX_TITLE_CHARS} 字，已截断")
            title = title[:MAX_TITLE_CHARS]
        subtitle = str(raw_scene.get("subtitle") or raw_scene.get("caption") or "").strip()
        if len(subtitle) > MAX_SUBTITLE_CHARS:
            warnings.append(f"{prefix}.subtitle 超过 {MAX_SUBTITLE_CHARS} 字，已截断")
            subtitle = subtitle[:MAX_SUBTITLE_CHARS]
        if title or subtitle:
            has_text = True

        voiceover = str(raw_scene.get("voiceover") or "").strip()
        if len(voiceover) > MAX_VOICEOVER_CHARS:
            warnings.append(f"{prefix}.voiceover 超过 {MAX_VOICEOVER_CHARS} 字，已截断")
            voiceover = voiceover[:MAX_VOICEOVER_CHARS]
        voice = str(raw_scene.get("voice") or "").strip()[:60]
        if voiceover:
            has_voiceover = True

        audio_path = ""
        if raw_scene.get("audio") not in (None, ""):
            path, err = _resolve_asset(
                raw_scene.get("audio"), bases, roots, AUDIO_EXTENSIONS, f"{prefix}.audio "
            )
            if err:
                errors.append(err)
            else:
                audio_path = str(path)
                has_audio = True
        elif voiceover:
            # 口播文案在渲染时合成语音并自动对齐镜头时长
            has_audio = True

        transition = str(raw_scene.get("transition") or "none").strip().lower()
        if transition not in {"none", "fade"}:
            warnings.append(f"{prefix}.transition={transition!r} 不支持，已按 none 处理")
            transition = "none"

        # 剪辑参数：仅对视频背景生效（素材起点 / 倍速 / 原声音量）
        trim_start = 0.0
        speed = 1.0
        source_volume = 0.0
        if background == "video" and resolved_bg:
            trim_raw = raw_scene.get("trim_start", raw_scene.get("clip_start", 0))
            if trim_raw not in (None, ""):
                try:
                    trim_start = float(trim_raw)
                except (TypeError, ValueError):
                    warnings.append(f"{prefix}.trim_start 不是数字，已按 0 处理")
                    trim_start = 0.0
                else:
                    if trim_start < 0 or trim_start > MAX_TRIM_START:
                        errors.append(
                            f"{prefix}.trim_start 需在 0~{MAX_TRIM_START:g} 秒之间，当前 {trim_start:g}"
                        )
                        trim_start = max(0.0, min(MAX_TRIM_START, trim_start))
                    trim_start = round(trim_start, 3)
            speed_raw = raw_scene.get("speed", 1)
            if speed_raw not in (None, ""):
                try:
                    speed = float(speed_raw)
                except (TypeError, ValueError):
                    warnings.append(f"{prefix}.speed 不是数字，已按 1 处理")
                    speed = 1.0
                else:
                    if speed < MIN_PLAYBACK_SPEED or speed > MAX_PLAYBACK_SPEED:
                        errors.append(
                            f"{prefix}.speed 需在 {MIN_PLAYBACK_SPEED:g}~{MAX_PLAYBACK_SPEED:g} 之间，当前 {speed:g}"
                        )
                        speed = max(MIN_PLAYBACK_SPEED, min(MAX_PLAYBACK_SPEED, speed))
                    speed = round(speed, 3)
            source_raw = raw_scene.get("source_volume", 0)
            if source_raw not in (None, ""):
                try:
                    source_volume = float(source_raw)
                except (TypeError, ValueError):
                    warnings.append(f"{prefix}.source_volume 不是数字，已按 0 处理")
                    source_volume = 0.0
                else:
                    if source_volume < 0 or source_volume > 1:
                        warnings.append(
                            f"{prefix}.source_volume 超出 0~1，已收敛为 {max(0.0, min(1.0, source_volume)):.2f}"
                        )
                        source_volume = max(0.0, min(1.0, source_volume))
                    source_volume = round(source_volume, 3)
            if trim_start > 0 or source_volume > 0:
                try:
                    source_probe = probe_video(resolved_bg)
                except Exception:  # noqa: BLE001 - 探测失败不阻断校验
                    source_probe = {"ok": False}
                source_duration = float(source_probe.get("duration") or 0)
                if source_probe.get("ok"):
                    if trim_start >= source_duration > 0:
                        warnings.append(
                            f"{prefix}.trim_start={trim_start:g}s 超过素材时长 {source_duration:g}s，已按 0 处理"
                        )
                        trim_start = 0.0
                    effective = max(0.0, source_duration - trim_start) * speed
                    if effective + 0.1 < duration:
                        warnings.append(
                            f"{prefix} 素材可用长度约 {effective:.1f}s，小于镜头时长 {duration:.1f}s，画面将循环播放"
                        )
                    if source_volume > 0 and not source_probe.get("has_audio"):
                        warnings.append(f"{prefix} 素材没有音轨，source_volume 已按 0 处理")
                        source_volume = 0.0

        script_fields: dict[str, str] = {}
        for key in SCRIPT_SCENE_FIELDS:
            value = str(raw_scene.get(key) or "").strip()
            if value:
                script_fields[key] = value[: SCRIPT_FIELD_LIMITS[key]]

        scenes.append(
            {
                "id": scene_id,
                "duration": duration,
                "background": background,
                "color": raw_scene.get("color") or "#101828",
                "color_rgb": color_rgb,
                "image_path": resolved_bg if background == "image" else "",
                "video_path": resolved_bg if background == "video" else "",
                "title": title,
                "subtitle": subtitle,
                "voiceover": voiceover,
                "voice": voice,
                "audio_path": audio_path,
                "transition": transition,
                "trim_start": trim_start,
                "speed": speed,
                "source_volume": source_volume,
                **script_fields,
            }
        )

    if brand_spec:
        outro_spec = brand_spec["outro"]
        if outro_spec["title"] or outro_spec["subtitle"] or outro_spec["voiceover"]:
            if len(scenes) >= MAX_SCENES:
                errors.append(f"添加品牌片尾后超过最多 {MAX_SCENES} 镜，请减少分镜")
            else:
                scenes.append(
                    {
                        "id": "outro",
                        "duration": outro_spec["duration"],
                        "background": "color",
                        "color": outro_spec["color"],
                        "color_rgb": outro_spec["color_rgb"],
                        "image_path": "",
                        "video_path": "",
                        "title": outro_spec["title"],
                        "subtitle": outro_spec["subtitle"],
                        "voiceover": outro_spec["voiceover"],
                        "voice": "",
                        "audio_path": "",
                        "transition": "fade",
                        "generated_outro": True,
                    }
                )
                total_duration += float(outro_spec["duration"])
                if outro_spec["title"] or outro_spec["subtitle"]:
                    has_text = True
                if outro_spec["voiceover"]:
                    has_voiceover = True
                    has_audio = True

    if total_duration > MAX_TOTAL_DURATION:
        errors.append(f"分镜总时长 {total_duration:.1f}s 超过上限 {MAX_TOTAL_DURATION:.0f}s")
    if bgm_spec:
        has_audio = True
    if scenes and not has_text:
        warnings.append("所有分镜都没有 title/subtitle 文案，成片将只有背景画面")
    if has_text and not font_status()["available"]:
        warnings.append("未找到可用字体（可用 VIDEO_RENDER_FONT 指定字体文件），中文可能无法正常显示")
    if scenes and not has_audio:
        warnings.append("未配置口播/音效与 BGM，成片将带一条静音音轨")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings, "storyboard": None}

    normalized = {
        "version": SCHEMA_VERSION,
        "name": name,
        "width": width,
        "height": height,
        "fps": fps,
        "bgm": bgm_spec,
        "tts": tts_spec,
        "brand": brand_spec,
        "script": script_meta,
        "scenes": scenes,
        "total_duration": round(total_duration, 3),
        "has_audio": has_audio,
        "has_voiceover": has_voiceover,
    }
    return {"ok": True, "errors": [], "warnings": warnings, "storyboard": normalized}


# ---------------------------------------------------------------- 画面合成
def _cover_image(image: Image.Image, width: int, height: int) -> Image.Image:
    image = image.convert("RGB")
    scale = max(width / max(image.width, 1), height / max(image.height, 1))
    new_w = max(width, int(round(image.width * scale)))
    new_h = max(height, int(round(image.height * scale)))
    resized = image.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - width) // 2
    top = (new_h - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text or "").splitlines():
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        current = ""
        for char in paragraph:
            trial = current + char
            if not current or draw.textlength(trial, font=font) <= max_width:
                current = trial
                continue
            if char in _CLOSING_PUNCT:
                current += char
                continue
            lines.append(current)
            current = char
        if current:
            lines.append(current)
    if not lines:
        return []
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines


def _text_layer(spec: dict[str, Any], scene: dict[str, Any]) -> Image.Image | None:
    title = scene.get("title") or ""
    subtitle = scene.get("subtitle") or ""
    brand = spec.get("brand") if isinstance(spec.get("brand"), dict) else None
    has_brand = bool(
        brand
        and (
            brand.get("logo_path")
            or brand.get("watermark_text")
            or brand.get("disclaimer")
            or brand.get("brand_color_rgb")
        )
    )
    if not title and not subtitle and not has_brand:
        return None
    width, height = spec["width"], spec["height"]
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    # 上下渐变压暗，保证文案在亮色素材上也清晰可读（仅品牌叠层时不压暗画面）
    if title or subtitle:
        top_end = int(height * 0.52)
        bottom_start = int(height * 0.74)
        for y in range(height):
            alpha = 0
            if y < top_end:
                alpha = int(118 * (1 - y / max(top_end, 1)))
            elif y > bottom_start:
                alpha = int(150 * ((y - bottom_start) / max(height - bottom_start, 1)))
            if alpha > 0:
                draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))

    y_cursor = int(height * 0.34)
    if title:
        size = max(24, int(width * 0.085))
        font = _load_font(size, bold=True)
        lines = _wrap_text(draw, title, font, int(width * 0.86), 3)
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        gap = int(size * 0.24)
        block_h = len(lines) * line_h + max(len(lines) - 1, 0) * gap
        y = int(height * 0.32 - block_h / 2)
        stroke = max(2, size // 14)
        for line in lines:
            text_w = draw.textlength(line, font=font)
            draw.text(
                ((width - text_w) / 2, y),
                line,
                font=font,
                fill=(255, 255, 255, 255),
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, 200),
            )
            y += line_h + gap
        y_cursor = y

    if subtitle:
        size = max(18, int(width * 0.052))
        font = _load_font(size, bold=False)
        lines = _wrap_text(draw, subtitle, font, int(width * 0.80), 2)
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        gap = int(size * 0.2)
        block_h = len(lines) * line_h + max(len(lines) - 1, 0) * gap
        pad_x = int(size * 0.8)
        pad_y = int(size * 0.45)
        max_w = max(draw.textlength(line, font=font) for line in lines)
        box_w = int(max_w + pad_x * 2)
        box_h = int(block_h + pad_y * 2)
        bottom_margin = int(height * SUBTITLE_BOTTOM_MARGIN_RATIO)
        # 字幕默认贴近底部安全线；标题过长时下移避免与标题重叠（重叠底部安全区由预检提示）
        top = max(int(height * 0.55), y_cursor + max(12, int(size * 0.35)), height - bottom_margin - box_h)
        left = (width - box_w) // 2
        subtitle_fill = (0, 0, 0, 150)
        if brand and brand.get("brand_color_rgb"):
            rgb = brand["brand_color_rgb"]
            subtitle_fill = (int(rgb[0]), int(rgb[1]), int(rgb[2]), 185)
        draw.rounded_rectangle(
            [left, top, left + box_w, top + box_h],
            radius=max(8, int(size * 0.6)),
            fill=subtitle_fill,
        )
        y = top + pad_y
        for line in lines:
            text_w = draw.textlength(line, font=font)
            draw.text(
                ((width - text_w) / 2, y),
                line,
                font=font,
                fill=(255, 255, 255, 255),
            )
            y += line_h + gap

    if has_brand and brand:
        logo_position = str(brand.get("logo_position") or "top-left")
        has_logo = bool(brand.get("logo_path"))
        margin_x = int(width * 0.045)
        margin_y = int(height * 0.05)

        watermark = str(brand.get("watermark_text") or "").strip()
        if watermark:
            wm_size = max(16, int(width * 0.032))
            wm_font = _load_font(wm_size, bold=True)
            opacity = float(brand.get("watermark_opacity", 0.22))
            alpha = max(20, min(255, int(255 * opacity)))
            opposite = {
                "top-left": "top-right",
                "top-right": "top-left",
                "bottom-left": "top-left",
                "bottom-right": "top-right",
            }
            wm_position = opposite.get(logo_position, "top-right") if has_logo else "top-right"
            wm_lines = _wrap_text(draw, watermark, wm_font, int(width * 0.55), 1)
            if wm_lines:
                text_w = draw.textlength(wm_lines[0], font=wm_font)
                bbox = draw.textbbox((0, 0), wm_lines[0], font=wm_font)
                text_h = bbox[3] - bbox[1]
                x = margin_x if "left" in wm_position else width - margin_x - text_w
                y = margin_y if "top" in wm_position else height - int(height * 0.07) - text_h
                draw.text(
                    (x, y),
                    wm_lines[0],
                    font=wm_font,
                    fill=(255, 255, 255, alpha),
                    stroke_width=max(1, wm_size // 18),
                    stroke_fill=(0, 0, 0, min(alpha, 120)),
                )

        disclaimer = str(brand.get("disclaimer") or "").strip()
        if disclaimer:
            dis_size = max(14, int(width * 0.026))
            dis_font = _load_font(dis_size, bold=False)
            lines = _wrap_text(draw, disclaimer, dis_font, int(width * 0.88), 2)
            if lines:
                ascent, descent = dis_font.getmetrics()
                line_h = ascent + descent
                gap = int(dis_size * 0.15)
                block_h = len(lines) * line_h + max(len(lines) - 1, 0) * gap
                y = height - int(height * 0.028) - block_h
                for line in lines:
                    text_w = draw.textlength(line, font=dis_font)
                    draw.text(
                        ((width - text_w) / 2, y),
                        line,
                        font=dis_font,
                        fill=(255, 255, 255, 220),
                        stroke_width=max(1, dis_size // 16),
                        stroke_fill=(0, 0, 0, 180),
                    )
                    y += line_h + gap

        logo_path = brand.get("logo_path")
        if logo_path:
            try:
                with Image.open(logo_path) as source:
                    logo = source.convert("RGBA")
                target_w = max(16, int(width * float(brand.get("logo_scale", 0.12))))
                max_h = int(height * 0.12)
                ratio = min(target_w / max(logo.width, 1), max_h / max(logo.height, 1))
                logo = logo.resize(
                    (max(1, int(logo.width * ratio)), max(1, int(logo.height * ratio))),
                    Image.LANCZOS,
                )
                opacity = max(0.1, min(1.0, float(brand.get("logo_opacity", 1.0))))
                if opacity < 1:
                    alpha_channel = logo.getchannel("A").point(lambda a: int(a * opacity))
                    logo.putalpha(alpha_channel)
                x = margin_x if "left" in logo_position else width - margin_x - logo.width
                y = margin_y if "top" in logo_position else height - int(height * 0.06) - logo.height
                layer.alpha_composite(logo, (max(0, x), max(0, y)))
            except OSError:
                logger.warning("品牌 Logo 读取失败：%s", logo_path, exc_info=True)
    return layer


def estimate_text_boxes(spec: dict[str, Any], scene: dict[str, Any]) -> dict[str, list[int] | None]:
    """按 `_text_layer` 的排版公式估算标题/字幕包围盒 [x0, y0, x1, y1]（像素），用于安全区预检。"""
    width, height = spec["width"], spec["height"]
    title = scene.get("title") or ""
    subtitle = scene.get("subtitle") or ""
    boxes: dict[str, list[int] | None] = {"title": None, "subtitle": None}
    if not title and not subtitle:
        return boxes
    dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
    y_cursor = int(height * 0.34)
    if title:
        size = max(24, int(width * 0.085))
        font = _load_font(size, bold=True)
        lines = _wrap_text(dummy, title, font, int(width * 0.86), 3)
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        gap = int(size * 0.24)
        block_h = len(lines) * line_h + max(len(lines) - 1, 0) * gap
        y0 = int(height * 0.32 - block_h / 2)
        max_w = max((dummy.textlength(line, font=font) for line in lines), default=0)
        boxes["title"] = [
            int(round((width - max_w) / 2)),
            y0,
            int(round((width + max_w) / 2)),
            y0 + block_h,
        ]
        y_cursor = y0 + len(lines) * (line_h + gap)
    if subtitle:
        size = max(18, int(width * 0.052))
        font = _load_font(size, bold=False)
        lines = _wrap_text(dummy, subtitle, font, int(width * 0.80), 2)
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        gap = int(size * 0.2)
        block_h = len(lines) * line_h + max(len(lines) - 1, 0) * gap
        pad_x = int(size * 0.8)
        pad_y = int(size * 0.45)
        max_w = max((dummy.textlength(line, font=font) for line in lines), default=0)
        box_w = int(max_w + pad_x * 2)
        box_h = int(block_h + pad_y * 2)
        bottom_margin = int(height * SUBTITLE_BOTTOM_MARGIN_RATIO)
        top = max(int(height * 0.55), y_cursor + max(12, int(size * 0.35)), height - bottom_margin - box_h)
        left = (width - box_w) // 2
        boxes["subtitle"] = [left, top, left + box_w, top + box_h]
    return boxes


def _compose_still_frame(spec: dict[str, Any], scene: dict[str, Any], out_png: Path) -> None:
    width, height = spec["width"], spec["height"]
    if scene["background"] == "image":
        with Image.open(scene["image_path"]) as source:
            base = _cover_image(source, width, height)
    else:
        base = Image.new("RGB", (width, height), tuple(scene["color_rgb"]))
    layer = _text_layer(spec, scene)
    if layer is not None:
        base = Image.alpha_composite(base.convert("RGBA"), layer).convert("RGB")
    base.save(out_png, format="PNG")


def _write_overlay(spec: dict[str, Any], scene: dict[str, Any], out_png: Path) -> bool:
    layer = _text_layer(spec, scene)
    if layer is None:
        return False
    layer.save(out_png, format="PNG")
    return True


# ---------------------------------------------------------------- 渲染
def _render_scene(
    spec: dict[str, Any],
    scene: dict[str, Any],
    work_dir: Path,
    index: int,
) -> Path:
    width, height, fps = spec["width"], spec["height"], spec["fps"]
    duration = f"{float(scene['duration']):.3f}"
    fade = (
        f",fade=t=in:st=0:d={min(0.25, float(scene['duration']) / 3):.2f}"
        if scene["transition"] == "fade"
        else ""
    )
    outputs: list[str] = []
    inputs: list[str] = []

    if scene["background"] == "video":
        trim_start = float(scene.get("trim_start") or 0.0)
        speed = float(scene.get("speed") or 1.0)
        source_volume = float(scene.get("source_volume") or 0.0)
        inputs += ["-stream_loop", "-1", "-i", scene["video_path"]]
        trim_prefix = f",trim=start={trim_start:.3f}" if trim_start > 0 else ""
        speed_expr = f"(PTS-STARTPTS)/{speed:.4f}" if abs(speed - 1.0) > 1e-4 else "PTS-STARTPTS"
        overlay_path = work_dir / f"overlay_{index:02d}.png"
        has_overlay = _write_overlay(spec, scene, overlay_path)
        if has_overlay:
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", duration, "-i", str(overlay_path)]
            vfilter = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps}{trim_prefix},setpts={speed_expr},"
                f"trim=duration={duration},setpts=PTS-STARTPTS,setsar=1[bg];"
                f"[1:v]format=rgba[ov];[bg][ov]overlay=0:0:shortest=1{fade},format=yuv420p[v]"
            )
            audio_index = 2
        else:
            vfilter = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps}{trim_prefix},setpts={speed_expr},"
                f"trim=duration={duration},setpts=PTS-STARTPTS,"
                f"setsar=1{fade},format=yuv420p[v]"
            )
            audio_index = 1
    else:
        trim_start, speed, source_volume = 0.0, 1.0, 0.0
        frame_path = work_dir / f"frame_{index:02d}.png"
        _compose_still_frame(spec, scene, frame_path)
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", duration, "-i", str(frame_path)]
        vfilter = f"[0:v]scale={width}:{height},fps={fps},setsar=1{fade},format=yuv420p[v]"
        audio_index = 1

    if scene.get("audio_path"):
        inputs += ["-i", scene["audio_path"]]
    else:
        inputs += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    main_audio = (
        f"[{audio_index}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"apad=whole_dur={duration},atrim=0:{duration},asetpts=PTS-STARTPTS"
    )
    if scene["background"] == "video" and source_volume > 0:
        orig_parts = [
            "[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        ]
        if trim_start > 0:
            orig_parts.append(f"atrim=start={trim_start:.3f}")
        orig_parts.append("asetpts=PTS-STARTPTS")
        if abs(speed - 1.0) > 1e-4:
            orig_parts.append(f"atempo={speed:.4f}")
        orig_parts.append(f"volume={source_volume:.3f}")
        orig_parts.append(f"apad=whole_dur={duration}")
        orig_parts.append(f"atrim=0:{duration}")
        afilter = (
            f"{','.join(orig_parts)}[orig];{main_audio}[main];"
            "[orig][main]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]"
        )
    else:
        afilter = f"{main_audio}[a]"
    segment_name = f"seg_{index:02d}.mp4"
    outputs += [segment_name]
    cmd = [
        "-y",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        *inputs,
        "-filter_complex",
        f"{vfilter};{afilter}",
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-t",
        duration,
        "-c:v",
        "libx264",
        "-preset",
        RENDER_PRESET,
        "-crf",
        RENDER_CRF,
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        *outputs,
    ]
    timeout = max(90, int(float(scene["duration"]) * 20))
    result = _run_ffmpeg(cmd, timeout=timeout, cwd=work_dir)
    if result.returncode != 0 or not (work_dir / segment_name).is_file():
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise VideoRenderError(f"第 {index + 1} 镜渲染失败：{stderr[-300:] or '未知错误'}")
    return work_dir / segment_name


def _concat_segments(segments: list[Path], work_dir: Path, total_duration: float) -> Path:
    concat_file = work_dir / "concat.txt"
    lines = []
    for segment in segments:
        safe = segment.name.replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    combined = work_dir / "combined.mp4"
    result = _run_ffmpeg(
        [
            "-y",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            concat_file.name,
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            combined.name,
        ],
        timeout=max(90, int(total_duration * 6)),
        cwd=work_dir,
    )
    if result.returncode != 0 or not combined.is_file():
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise VideoRenderError(f"分镜合并失败：{stderr[-300:] or '未知错误'}")
    return combined


def _mix_bgm(combined: Path, spec: dict[str, Any], work_dir: Path) -> Path:
    bgm = spec.get("bgm") or {}
    if not bgm:
        return combined
    output = work_dir / "mixed.mp4"
    total = f"{float(spec['total_duration']):.3f}"
    volume = float(bgm.get("volume", 0.25))
    result = _run_ffmpeg(
        [
            "-y",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            combined.name,
            "-stream_loop",
            "-1",
            "-i",
            str(bgm["bgm_path"]),
            "-filter_complex",
            "[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={volume:.3f}[bg];"
            "[0:a][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
            "-map",
            "0:v:0",
            "-map",
            "[a]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            total,
            "-movflags",
            "+faststart",
            output.name,
        ],
        timeout=max(90, int(float(spec["total_duration"]) * 6)),
        cwd=work_dir,
    )
    if result.returncode != 0 or not output.is_file():
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise VideoRenderError(f"BGM 混音失败：{stderr[-300:] or '未知错误'}")
    return output


def _render_into(spec: dict[str, Any], work_dir: Path, target: Path) -> dict[str, Any]:
    """把规范化后的分镜渲染到 target（mp4）。返回渲染摘要。"""
    started = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        segments = [
            _render_scene(spec, scene, work_dir, index)
            for index, scene in enumerate(spec["scenes"])
        ]
        combined = _concat_segments(segments, work_dir, float(spec["total_duration"]))
        final = _mix_bgm(combined, spec, work_dir)
        if final.resolve() != target.resolve():
            shutil.copyfile(final, target)
        size_bytes = target.stat().st_size if target.is_file() else 0
        return {
            "width": spec["width"],
            "height": spec["height"],
            "fps": spec["fps"],
            "target_duration": spec["total_duration"],
            "scenes": len(spec["scenes"]),
            "size_bytes": size_bytes,
            "expect_audio_signal": bool(spec.get("has_audio")),
            "voiceover_count": sum(1 for scene in spec["scenes"] if scene.get("voiceover")),
            "elapsed_sec": round(time.perf_counter() - started, 2),
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------- 成片校验
def probe_video(path: Path | str) -> dict[str, Any]:
    """读取视频时长、分辨率、帧率、编码与音轨信息。"""
    file_path = Path(path)
    info: dict[str, Any] = {
        "ok": False,
        "duration": 0.0,
        "width": 0,
        "height": 0,
        "fps": 0.0,
        "video_codec": "",
        "pix_fmt": "",
        "audio_codec": "",
        "has_audio": False,
        "error": "",
    }
    if not file_path.is_file():
        info["error"] = "文件不存在"
        return info
    try:
        result = _run_ffmpeg(
            ["-hide_banner", "-nostdin", "-i", str(file_path)], timeout=PROBE_TIMEOUT_SEC
        )
    except VideoRenderError as exc:
        info["error"] = str(exc)
        return info
    stderr = (result.stderr or b"").decode("utf-8", errors="replace")
    match = re.search(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", stderr)
    if not match:
        info["error"] = "无法解析视频时长，文件可能损坏或格式不受支持"
        return info
    hours, minutes, seconds = match.groups()
    info["duration"] = round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3)

    video_line = next((line for line in stderr.splitlines() if " Video: " in line), "")
    if video_line:
        codec_match = re.search(r"Video:\s*([A-Za-z0-9_]+)", video_line)
        info["video_codec"] = codec_match.group(1).lower() if codec_match else ""
        pix_match = re.search(r",\s*(yuv[a-z0-9]+|rgb[a-z0-9]+|nv12|gray|gbrp)", video_line)
        info["pix_fmt"] = pix_match.group(1).lower() if pix_match else ""
        size_match = re.search(r"(?<![0-9x])(\d{2,5})x(\d{2,5})(?![0-9x])", video_line)
        if size_match:
            info["width"], info["height"] = int(size_match.group(1)), int(size_match.group(2))
        fps_match = re.search(r"(\d+(?:\.\d+)?)\s*fps", video_line)
        if fps_match:
            info["fps"] = round(float(fps_match.group(1)), 3)

    audio_line = next((line for line in stderr.splitlines() if " Audio: " in line), "")
    if audio_line:
        codec_match = re.search(r"Audio:\s*([A-Za-z0-9_]+)", audio_line)
        info["audio_codec"] = codec_match.group(1).lower() if codec_match else ""
        info["has_audio"] = True
    info["ok"] = bool(info["video_codec"]) and info["duration"] > 0
    if not info["ok"] and not info["error"]:
        info["error"] = "未识别到有效的视频流"
    return info


def _sample_frame_stats(path: Path, duration: float) -> list[dict[str, float]]:
    stats: list[dict[str, float]] = []
    if duration <= 0:
        return stats
    for fraction in _FRAME_FRACTIONS:
        timestamp = min(max(duration * fraction, 0.02), max(duration - 0.02, 0.02))
        try:
            result = _run_ffmpeg(
                [
                    "-hide_banner",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ],
                timeout=30,
            )
        except VideoRenderError:
            continue
        if result.returncode != 0 or not result.stdout:
            continue
        try:
            with Image.open(io.BytesIO(result.stdout)) as image:
                gray = image.convert("L")
                stat = ImageStat.Stat(gray)
                stats.append(
                    {
                        "t": round(timestamp, 2),
                        "mean": round(float(stat.mean[0]), 2),
                        "std": round(float(stat.stddev[0]), 2),
                    }
                )
        except Exception:  # noqa: BLE001 - 抽帧统计失败不影响主校验
            continue
    return stats


def _audio_levels(path: Path) -> tuple[float | None, float | None]:
    try:
        result = _run_ffmpeg(
            [
                "-hide_banner",
                "-nostdin",
                "-i",
                str(path),
                "-vn",
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ],
            timeout=60,
        )
    except VideoRenderError:
        return None, None
    stderr = (result.stderr or b"").decode("utf-8", errors="replace")
    mean_match = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", stderr)
    max_match = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", stderr)
    mean = float(mean_match.group(1)) if mean_match else None
    peak = float(max_match.group(1)) if max_match else None
    return mean, peak


def validate_video(
    path: Path | str,
    expected: dict[str, Any] | None = None,
    *,
    tolerance: float | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """成片校验：文件、探针、时长、分辨率、帧率、编码、音轨、完整解码、抽帧画面、音量。

    expected 可含 width / height / fps / duration / has_audio / expect_audio_signal。
    返回 {ok, errors, warnings, checks, probe}。
    """
    file_path = Path(path)
    expected = expected or {}
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add(name: str, ok: bool, detail: str, level: str = "error") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "level": level})
        if ok:
            return
        if level == "error":
            errors.append(detail)
        else:
            warnings.append(detail)

    if not file_path.is_file():
        add("文件存在", False, f"成片文件不存在：{file_path.name}")
        return {"ok": False, "errors": errors, "warnings": warnings, "checks": checks, "probe": {}}
    size_bytes = file_path.stat().st_size
    add("文件存在", size_bytes > 0, f"文件大小 {size_bytes / 1024:.1f} KB")

    probe = probe_video(file_path)
    add("格式探针", probe["ok"], probe.get("error") or f"时长 {probe['duration']}s · {probe['width']}x{probe['height']} · {probe['fps']}fps")
    if not probe["ok"]:
        return {"ok": False, "errors": errors, "warnings": warnings, "checks": checks, "probe": probe}

    exp_width = int(expected.get("width") or 0)
    exp_height = int(expected.get("height") or 0)
    if exp_width and exp_height:
        ok = probe["width"] == exp_width and probe["height"] == exp_height
        add(
            "分辨率",
            ok,
            f"实测 {probe['width']}x{probe['height']}，目标 {exp_width}x{exp_height}",
        )
    exp_fps = float(expected.get("fps") or 0)
    if exp_fps:
        ok = abs(probe["fps"] - exp_fps) <= 0.5
        add("帧率", ok, f"实测 {probe['fps']}fps，目标 {exp_fps:g}fps")
    exp_duration = float(expected.get("duration") or 0)
    if exp_duration > 0:
        tol = tolerance if tolerance is not None else max(0.35, min(1.0, 0.06 * exp_duration + 0.15))
        ok = abs(probe["duration"] - exp_duration) <= tol
        add(
            "时长",
            ok,
            f"实测 {probe['duration']}s，目标 {exp_duration:.2f}s（允许误差 ±{tol:.2f}s）",
        )

    add("视频编码", probe["video_codec"] == "h264" and probe["pix_fmt"] == "yuv420p",
        f"视频编码 {probe['video_codec'] or '未知'} / 像素格式 {probe['pix_fmt'] or '未知'}（要求 h264 / yuv420p）")

    want_audio = bool(expected.get("has_audio", True))
    if want_audio:
        ok = probe["has_audio"] and probe["audio_codec"] == "aac"
        add("音轨", ok, f"音频编码 {probe['audio_codec'] or '无音轨'}（要求 aac 音轨）")
    else:
        add("音轨", True, f"音频编码 {probe['audio_codec'] or '无音轨'}")

    # 完整解码：任何解码报错都视为成片损坏
    decode_timeout = timeout or max(60, int(probe["duration"] * 4) + 30)
    try:
        decode = _run_ffmpeg(
            ["-hide_banner", "-nostdin", "-v", "error", "-i", str(file_path), "-f", "null", "-"],
            timeout=decode_timeout,
        )
        decode_err = (decode.stderr or b"").decode("utf-8", errors="replace").strip()
        ok = decode.returncode == 0 and not decode_err
        add("完整解码", ok, "解码无报错" if ok else f"解码报错：{decode_err[-200:]}")
    except VideoRenderError as exc:
        add("完整解码", False, f"解码检查失败：{exc}")

    stats = _sample_frame_stats(file_path, probe["duration"])
    if stats:
        min_mean = min(item["mean"] for item in stats)
        max_std = max(item["std"] for item in stats)
        all_black = all(item["mean"] < 8 and item["std"] < 3 for item in stats)
        add(
            "画面内容",
            not all_black,
            ("抽检帧全部接近纯黑，疑似黑屏" if all_black else "画面正常")
            + f"（抽检 {len(stats)} 帧：最低亮度 {min_mean}，最大对比度 {max_std}）",
        )
        if not all_black and max_std < 1.5:
            add("画面层次", False, "抽检帧为纯色画面，没有任何文字或素材变化", level="warning")
    else:
        add("画面内容", False, "无法抽取样本帧进行画面检查", level="warning")

    if want_audio and expected.get("expect_audio_signal"):
        mean_db, peak_db = _audio_levels(file_path)
        if mean_db is None and peak_db is None:
            add("音量", False, "无法读取音频电平", level="warning")
        else:
            peak = peak_db if peak_db is not None else -99.0
            ok = peak > -60.0
            add(
                "音量",
                ok,
                f"音频电平 mean {mean_db if mean_db is not None else '—'} dB / max {peak_db if peak_db is not None else '—'} dB",
            )

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "probe": probe,
    }


# ---------------------------------------------------------------- 分镜解析与批处理
def _unwrap_storyboards(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        if isinstance(data.get("scenes"), list):
            return [data]
        if isinstance(data.get("storyboards"), list):
            return [
                item
                for item in data["storyboards"]
                if isinstance(item, dict) and isinstance(item.get("scenes"), list)
            ]
        return []
    if isinstance(data, list):
        return [
            item
            for item in data
            if isinstance(item, dict) and isinstance(item.get("scenes"), list)
        ]
    return []


def _extract_json_objects(text: str) -> list[Any]:
    """从文本里提取平衡花括号的 JSON 对象/数组（容忍前后自然语言与代码块）。"""
    found: list[Any] = []
    length = len(text)
    index = 0
    while index < length:
        char = text[index]
        if char not in "{[":
            index += 1
            continue
        depth = 0
        in_string = False
        escape = False
        end = -1
        opener, closer = char, ("}" if char == "{" else "]")
        for pos in range(index, length):
            current = text[pos]
            if in_string:
                if escape:
                    escape = False
                elif current == "\\":
                    escape = True
                elif current == '"':
                    in_string = False
                continue
            if current == '"':
                in_string = True
                continue
            if current == opener:
                depth += 1
            elif current == closer:
                depth -= 1
                if depth == 0:
                    end = pos
                    break
        if end == -1:
            index += 1
            continue
        chunk = text[index : end + 1]
        try:
            parsed = json.loads(chunk)
        except (json.JSONDecodeError, ValueError):
            index += 1
            continue
        found.append(parsed)
        index = end + 1
    return found


def extract_storyboards_from_text(text: str) -> list[dict[str, Any]]:
    """从用户消息/附件文本中提取分镜 JSON（支持 `json` 代码块、裸对象、数组、storyboards 包装）。"""
    raw = str(text or "")
    if not raw.strip() or len(raw) > 300_000:
        return []
    candidates: list[Any] = []
    for block in re.findall(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.IGNORECASE):
        try:
            candidates.append(json.loads(block.strip()))
        except (json.JSONDecodeError, ValueError):
            continue
    candidates.extend(_extract_json_objects(raw))
    storyboards: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        for storyboard in _unwrap_storyboards(candidate):
            key = json.dumps(storyboard, ensure_ascii=False, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            storyboards.append(storyboard)
            if len(storyboards) >= MAX_BATCH_ITEMS:
                return storyboards
    return storyboards


def load_storyboards_file(path: Path | str) -> list[dict[str, Any]]:
    """读取单个分镜 JSON 文件，返回可直接交给 render_batch 的条目列表。"""
    file_path = Path(path)
    label = file_path.stem
    base_dir = str(file_path.parent)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        return [{"label": label, "error": f"JSON 解析失败：{exc}", "base_dir": base_dir}]
    storyboards = _unwrap_storyboards(data)
    if not storyboards:
        return [
            {
                "label": label,
                "error": "文件不是有效的分镜 JSON（需要包含 scenes 数组）",
                "base_dir": base_dir,
            }
        ]
    entries: list[dict[str, Any]] = []
    for idx, storyboard in enumerate(storyboards):
        item = dict(storyboard)
        if not str(item.get("name") or "").strip():
            item["name"] = label if len(storyboards) == 1 else f"{label}_{idx + 1}"
        entries.append({"label": str(item["name"]), "storyboard": item, "base_dir": base_dir})
    return entries


def load_storyboards_dir(directory: Path | str | None = None) -> list[dict[str, Any]]:
    """读取分镜目录下的 *.json，返回可直接交给 render_batch 的条目列表。"""
    folder = Path(directory) if directory else STORYBOARD_DIR
    if not folder.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        entries.extend(load_storyboards_file(path))
    return entries


def _new_job_id() -> str:
    return f"vr_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"


def _normalize_entry(entry: Any, default_base_dir: Any) -> dict[str, Any]:
    if isinstance(entry, dict) and ("storyboard" in entry or "error" in entry):
        return {
            "label": str(entry.get("label") or ""),
            "storyboard": entry.get("storyboard"),
            "base_dir": entry.get("base_dir") or default_base_dir,
            "error": str(entry.get("error") or ""),
            "aspect": str(entry.get("aspect") or ""),
        }
    return {
        "label": "",
        "storyboard": entry,
        "base_dir": default_base_dir,
        "error": "",
        "aspect": "",
    }


def _unique_file_base(desired: str, used: set[str]) -> str:
    base = _safe_filename(desired)
    candidate = base
    counter = 2
    while candidate.lower() in used:
        candidate = f"{base}_{counter}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def _run_item(
    entry: dict[str, Any],
    *,
    file_base: str,
    job_dir: Path,
    allowed_roots: tuple[Path, ...],
    do_validate: bool,
) -> dict[str, Any]:
    started = time.perf_counter()
    label = entry["label"] or ""
    if entry.get("error"):
        return {
            "name": label or file_base,
            "file": "",
            "ok": False,
            "rendered": False,
            "schema_ok": False,
            "error": entry["error"],
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "render": None,
            "validation": None,
            "storyboard": None,
        }
    storyboard = entry["storyboard"]
    if isinstance(storyboard, dict) and not str(storyboard.get("name") or "").strip() and label:
        storyboard = {**storyboard, "name": label}
    checked = validate_storyboard(
        storyboard,
        base_dir=entry.get("base_dir"),
        allowed_roots=allowed_roots,
    )
    if not checked["ok"]:
        name = str((storyboard or {}).get("name") or label or file_base) if isinstance(storyboard, dict) else (label or file_base)
        return {
            "name": name,
            "file": "",
            "ok": False,
            "rendered": False,
            "schema_ok": False,
            "error": "分镜校验失败：" + "；".join(checked["errors"][:5]),
            "schema_errors": checked["errors"],
            "schema_warnings": checked["warnings"],
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "render": None,
            "validation": None,
            "storyboard": None,
        }
    spec = checked["storyboard"]
    try:
        spec = prepare_voiceover(spec)
    except VideoRenderError as exc:
        return {
            "name": str(spec.get("name") or label or file_base),
            "file": "",
            "ok": False,
            "rendered": False,
            "schema_ok": True,
            "error": str(exc),
            "schema_warnings": checked["warnings"],
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "render": None,
            "validation": None,
            "storyboard": _public_storyboard(spec),
            "aspect": entry.get("aspect") or "",
        }
    display_name = str(spec["name"])
    target = job_dir / f"{file_base}.mp4"
    work_dir = job_dir / "_work" / file_base
    try:
        render = _render_into(spec, work_dir, target)
    except VideoRenderError as exc:
        return {
            "name": display_name,
            "file": target.name if target.is_file() else "",
            "ok": False,
            "rendered": target.is_file(),
            "schema_ok": True,
            "error": str(exc),
            "schema_warnings": checked["warnings"],
            "elapsed_sec": round(time.perf_counter() - started, 2),
            "render": None,
            "validation": None,
            "storyboard": _public_storyboard(spec),
            "aspect": entry.get("aspect") or "",
        }
    render["size_bytes"] = target.stat().st_size if target.is_file() else 0
    validation = None
    if do_validate:
        validation = validate_video(
            target,
            {
                "width": render["width"],
                "height": render["height"],
                "fps": render["fps"],
                "duration": render["target_duration"],
                "has_audio": True,
                "expect_audio_signal": bool(render.get("expect_audio_signal")),
            },
        )
    ok = validation["ok"] if validation is not None else True
    item = {
        "name": display_name,
        "file": target.name,
        "ok": bool(ok),
        "rendered": target.is_file(),
        "schema_ok": True,
        "error": "" if ok else "成片校验未通过：" + "；".join(validation["errors"][:5]),
        "schema_warnings": checked["warnings"],
        "elapsed_sec": round(time.perf_counter() - started, 2),
        "render": render,
        "validation": validation,
        "storyboard": _public_storyboard(spec),
        "aspect": entry.get("aspect") or "",
    }
    sidecar = job_dir / f"{file_base}.render.json"
    try:
        sidecar.write_text(
            json.dumps(
                {
                    "storyboard": _public_storyboard(spec),
                    "source": _source_storyboard(spec),
                    "aspect": entry.get("aspect") or "",
                    "item": item,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("写入渲染报告失败：%s", sidecar, exc_info=True)
    return item


def _summary(items: list[dict[str, Any]], elapsed: float) -> dict[str, Any]:
    ok_count = sum(1 for item in items if item.get("ok"))
    return {
        "total": len(items),
        "ok": ok_count,
        "failed": len(items) - ok_count,
        "elapsed_sec": round(elapsed, 2),
    }


def render_batch(
    entries: list[Any],
    *,
    output_dir: Path | str | None = None,
    job_id: str | None = None,
    max_workers: int = 2,
    validate: bool = True,
    allowed_roots: Any = None,
    default_base_dir: Any = None,
) -> dict[str, Any]:
    """批量渲染分镜并校验，返回 manifest（同时落盘 manifest.json）。

    entries 元素支持：分镜 dict、{storyboard, base_dir, label}、{label, error}。
    """
    started = time.perf_counter()
    if not isinstance(entries, list) or not entries:
        raise VideoRenderError("没有可渲染的分镜：请提供分镜 JSON 或分镜目录")
    if len(entries) > MAX_BATCH_ITEMS:
        raise VideoRenderError(f"单次批量最多 {MAX_BATCH_ITEMS} 条分镜，当前 {len(entries)} 条")
    root = Path(output_dir) if output_dir is not None else OUTPUT_DIR
    job = job_id or _new_job_id()
    if not JOB_ID_RE.match(job):
        job = _new_job_id()
    job_dir = root / job
    job_dir.mkdir(parents=True, exist_ok=True)
    roots = _allowed_roots(allowed_roots)
    normalized_entries = [_normalize_entry(entry, default_base_dir) for entry in entries]

    used_names: set[str] = set()
    file_bases: list[str] = []
    for index, entry in enumerate(normalized_entries):
        desired = entry["label"]
        storyboard = entry["storyboard"]
        if isinstance(storyboard, dict):
            desired = str(storyboard.get("name") or desired)
        if not desired:
            desired = f"video_{index + 1:02d}"
        file_bases.append(_unique_file_base(desired, used_names))

    workers = max(1, min(int(max_workers or 1), len(normalized_entries), 4))
    if workers == 1:
        items = [
            _run_item(
                entry,
                file_base=file_bases[index],
                job_dir=job_dir,
                allowed_roots=roots,
                do_validate=validate,
            )
            for index, entry in enumerate(normalized_entries)
        ]
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="video-render") as pool:
            futures = [
                pool.submit(
                    _run_item,
                    entry,
                    file_base=file_bases[index],
                    job_dir=job_dir,
                    allowed_roots=roots,
                    do_validate=validate,
                )
                for index, entry in enumerate(normalized_entries)
            ]
            items = [future.result() for future in futures]
    # 清理逐镜临时片段目录（各条已删除自己的子目录，这里移除空的 _work 父目录）
    shutil.rmtree(job_dir / "_work", ignore_errors=True)

    manifest = {
        "job_id": job,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "output_dir": job,
        "schema_version": SCHEMA_VERSION,
        "summary": _summary(items, time.perf_counter() - started),
        "items": items,
    }
    (job_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return manifest


def render_single(
    storyboard: Any,
    *,
    output_dir: Path | str | None = None,
    base_dir: Any = None,
    allowed_roots: Any = None,
    validate: bool = True,
) -> dict[str, Any]:
    """渲染单条分镜，返回 manifest（items[0] 为结果）。"""
    label = ""
    if isinstance(storyboard, dict):
        label = str(storyboard.get("name") or "").strip()
    return render_batch(
        [{"label": label, "storyboard": storyboard, "base_dir": base_dir}],
        output_dir=output_dir,
        max_workers=1,
        validate=validate,
        allowed_roots=allowed_roots,
        default_base_dir=base_dir,
    )


def validate_aspects(aspects: Any) -> list[str]:
    if aspects in (None, ""):
        return []
    if isinstance(aspects, str):
        aspects = [aspects]
    if not isinstance(aspects, (list, tuple)):
        raise VideoRenderError('aspects 必须是画幅数组，如 ["9:16", "1:1"]')
    result: list[str] = []
    for raw in aspects:
        text = str(raw or "").strip()
        if text not in ASPECT_SIZES:
            raise VideoRenderError(f"不支持画幅 {text!r}，可选：{'、'.join(ASPECT_SIZES)}")
        if text not in result:
            result.append(text)
    if len(result) > 4:
        raise VideoRenderError("单次最多选择 4 种画幅")
    return result


def adapt_storyboard_aspect(storyboard: dict[str, Any], aspect: str) -> dict[str, Any]:
    """复制分镜并改成目标画幅分辨率，名称追加 _1x1 / _4x5 等后缀避免成片重名。"""
    if aspect not in ASPECT_SIZES:
        raise VideoRenderError(f"不支持画幅 {aspect!r}")
    width, height = ASPECT_SIZES[aspect]
    adapted = copy.deepcopy(storyboard)
    adapted["width"] = width
    adapted["height"] = height
    base_name = str(adapted.get("name") or "video").strip() or "video"
    base_name = re.sub(r"_(?:9x16|4x5|1x1|16x9)$", "", base_name)
    adapted["name"] = f"{base_name}_{ASPECT_TAGS[aspect]}"
    return adapted


def expand_aspect_entries(
    storyboard: dict[str, Any], aspects: Any, base_dir: Any = None
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for aspect in validate_aspects(aspects):
        adapted = adapt_storyboard_aspect(storyboard, aspect)
        entries.append(
            {
                "storyboard": adapted,
                "base_dir": base_dir,
                "aspect": aspect,
                "label": adapted["name"],
            }
        )
    return entries


def render_variants(
    storyboard: dict[str, Any],
    aspects: Any,
    *,
    base_dir: Any = None,
    output_dir: Path | str | None = None,
    validate: bool = True,
) -> dict[str, Any]:
    """按多个画幅（9:16 / 4:5 / 1:1 / 16:9）一次渲染一套成片，返回同一个 manifest。"""
    entries = expand_aspect_entries(storyboard, aspects, base_dir)
    if not entries:
        raise VideoRenderError("请至少选择一个画幅")
    return render_batch(
        entries,
        output_dir=output_dir,
        max_workers=min(2, len(entries)),
        validate=validate,
        default_base_dir=base_dir,
    )


# ---------------------------------------------------------------- job 读取 / 重校验
def _job_dir(job_id: str) -> Path | None:
    if not JOB_ID_RE.match(str(job_id or "")):
        return None
    folder = OUTPUT_DIR / job_id
    return folder if folder.is_dir() else None


def get_job(job_id: str) -> dict[str, Any] | None:
    folder = _job_dir(job_id)
    if folder is None:
        return None
    manifest_path = folder / "manifest.json"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def list_jobs(limit: int = 30) -> list[dict[str, Any]]:
    if not OUTPUT_DIR.is_dir():
        return []
    jobs: list[dict[str, Any]] = []
    for manifest_path in OUTPUT_DIR.glob("vr_*/manifest.json"):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        jobs.append(
            {
                "job_id": data.get("job_id", manifest_path.parent.name),
                "created_at": str(data.get("created_at") or ""),
                "summary": data.get("summary") or {},
                "items": [
                    {
                        "name": str(item.get("name") or ""),
                        "file": str(item.get("file") or ""),
                        "ok": bool(item.get("ok")),
                        "error": str(item.get("error") or ""),
                    }
                    for item in (data.get("items") or [])
                    if isinstance(item, dict)
                ],
            }
        )
    jobs.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return jobs[: max(1, int(limit))]


def job_video_path(job_id: str, filename: str) -> Path | None:
    folder = _job_dir(job_id)
    manifest = get_job(job_id)
    if folder is None or manifest is None:
        return None
    safe_name = str(filename or "")
    allowed_files = {
        str(item.get("file") or "")
        for item in (manifest.get("items") or [])
        if isinstance(item, dict) and item.get("file")
    }
    if safe_name not in allowed_files:
        return None
    candidate = (folder / safe_name).resolve()
    if folder.resolve() not in candidate.parents or not candidate.is_file():
        return None
    return candidate


def revalidate_job(job_id: str) -> dict[str, Any] | None:
    """重新校验 job 内所有成片，并回写 manifest。"""
    folder = _job_dir(job_id)
    manifest = get_job(job_id)
    if folder is None or manifest is None:
        return None
    items = manifest.get("items") or []
    for item in items:
        if not isinstance(item, dict) or not item.get("file"):
            continue
        render = item.get("render") or {}
        target = folder / str(item["file"])
        if not target.is_file():
            item["ok"] = False
            item["error"] = "成片文件不存在"
            continue
        validation = validate_video(
            target,
            {
                "width": int(render.get("width") or 0),
                "height": int(render.get("height") or 0),
                "fps": float(render.get("fps") or 0),
                "duration": float(render.get("target_duration") or 0),
                "has_audio": True,
                "expect_audio_signal": bool(render.get("expect_audio_signal")),
            },
        )
        item["validation"] = validation
        item["rendered"] = True
        item["ok"] = bool(validation["ok"])
        item["error"] = "" if validation["ok"] else "成片校验未通过：" + "；".join(validation["errors"][:5])
    manifest["summary"] = _summary(items, 0.0)
    try:
        (folder / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
    except OSError:
        logger.warning("回写 manifest 失败：%s", folder, exc_info=True)
    return manifest


# ---------------------------------------------------------------- 展示与触发判断
def ensure_dirs() -> None:
    for folder in (STORYBOARD_DIR, ASSET_DIR, OUTPUT_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def storyboard_summary(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """规范化分镜的对外摘要（不含本地绝对素材路径）。"""
    return _public_storyboard(spec) if spec else None


def resolve_asset_dir(raw: str | None) -> Path | None:
    """把 API 传入的 asset_dir 解析到 config/video_render 内的已有目录。"""
    text = str(raw or "").strip()
    if not text:
        return None
    roots = _allowed_roots()
    candidate = Path(text)
    options = [candidate] if candidate.is_absolute() else [RENDER_ROOT / candidate, STORYBOARD_DIR / candidate]
    for option in options:
        try:
            resolved = option.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and _within_roots(resolved, roots):
            return resolved
        if resolved.exists() and not _within_roots(resolved, roots):
            raise VideoRenderError("asset_dir 仅允许 config/video_render 内的目录")
    raise VideoRenderError(f"asset_dir 不存在或不在 config/video_render 内：{text}")


def resolve_storyboard_dir(raw: str | None) -> Path:
    """把批量渲染传入的 directory 解析到 config/video_render 内的分镜目录（空值=默认目录）。"""
    text = str(raw or "").strip()
    if not text:
        return STORYBOARD_DIR
    roots = _allowed_roots()
    candidate = Path(text)
    options = (
        [candidate]
        if candidate.is_absolute()
        else [STORYBOARD_DIR / candidate, RENDER_ROOT / candidate, candidate]
    )
    for option in options:
        try:
            resolved = option.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and _within_roots(resolved, roots):
            return resolved
        if resolved.exists() and not _within_roots(resolved, roots):
            raise VideoRenderError("directory 仅允许 config/video_render 内的目录")
    raise VideoRenderError(f"分镜目录不存在或不在 config/video_render 内：{text}")


def status() -> dict[str, Any]:
    ffmpeg = ffmpeg_status()
    font = font_status()
    return {
        "ready": bool(ffmpeg["available"]),
        "ffmpeg": ffmpeg,
        "font": font,
        "schema_version": SCHEMA_VERSION,
        "dirs": {
            "storyboards": str(STORYBOARD_DIR),
            "assets": str(ASSET_DIR),
            "output": str(OUTPUT_DIR),
        },
        "limits": {
            "width_range": [MIN_SIDE, MAX_SIDE],
            "height_range": [MIN_SIDE, MAX_SIDE],
            "fps_range": [MIN_FPS, MAX_FPS],
            "scene_duration_range": [MIN_SCENE_DURATION, MAX_SCENE_DURATION],
            "max_scenes": MAX_SCENES,
            "max_total_duration": MAX_TOTAL_DURATION,
            "max_batch_items": MAX_BATCH_ITEMS,
        },
        "storyboard_count": len(load_storyboards_dir()),
        "tts": tts_status(),
        "aspects": [
            {"value": key, "width": size[0], "height": size[1], "tag": ASPECT_TAGS[key]}
            for key, size in ASPECT_SIZES.items()
        ],
        "usage": build_usage_text(),
    }


def build_usage_text() -> str:
    sample = "、".join(
        str(item.get("label")) for item in load_storyboards_dir() if item.get("label")
    )[:160]
    lines = [
        "视频渲染技能：把分镜 JSON 渲染成可投流的 MP4（H.264 / AAC / yuv420p），并逐项校验。",
        "",
        "**分镜 JSON 最小示例**",
        "```json",
        '{"name": "夏日新品_投流A", "width": 1080, "height": 1920, "fps": 30,',
        ' "scenes": [{"duration": 3, "color": "#101828", "title": "夏天出油到反光？",',
        '             "subtitle": "3 秒看懂油皮救星", "transition": "fade"}]}',
        "```",
        "- 每个分镜：`duration`（0.4~30 秒）+ 背景三选一（`image` / `video` / `color`），可选 `title`、`subtitle`、`audio`、`transition`（none/fade）",
        "- 全局可选：`bgm: {\"path\": \"bgm.mp3\", \"volume\": 0.25}`；素材放到 `config/video_render/assets/` 或分镜 JSON 同目录",
        "- 渲染完成后自动校验：时长 / 分辨率 / 帧率 / 编码 / 音轨 / 完整解码 / 抽帧画面 / 音量",
        "",
        "**触发方式**",
        "1. 直接把分镜 JSON 发给我，说「渲染这个分镜」",
        "2. 上传分镜 JSON 附件（可一次多个），说「批量渲染」",
        "3. 把分镜放进 `config/video_render/storyboards/`，说「批量渲染全部分镜」",
        "4. 接口：`POST /video-render/render`（单条）、`POST /video-render/batch`（批量）、`GET /video-render/jobs/{job_id}`（结果与下载）",
    ]
    if sample:
        lines.append(f"当前可用示例分镜：{sample}")
    return "\n".join(lines)


def build_report(manifest: dict[str, Any]) -> str:
    """把渲染 manifest 组织成中文 Markdown 报告（对话/任务通知复用）。"""
    summary = manifest.get("summary") or {}
    ok_count = int(summary.get("ok") or 0)
    failed = int(summary.get("failed") or 0)
    job_id = str(manifest.get("job_id") or "")
    lines = [
        f"## 视频渲染完成：成功 {ok_count} 条，失败 {failed} 条",
        "",
        f"渲染任务：`{job_id}` · 耗时 {summary.get('elapsed_sec', 0)} 秒",
        "",
        "| 分镜 | 成片 | 时长 | 分辨率 | 校验 | 说明 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in manifest.get("items") or []:
        if not isinstance(item, dict):
            continue
        render = item.get("render") or {}
        validation = item.get("validation") or {}
        name = str(item.get("name") or "—").replace("|", "\\|")
        file_name = str(item.get("file") or "—").replace("|", "\\|")
        duration = f"{float(render.get('target_duration') or 0):.1f}s" if render else "—"
        resolution = (
            f"{render.get('width')}x{render.get('height')} · {render.get('fps')}fps" if render else "—"
        )
        if item.get("ok"):
            verdict = "✅ 通过"
        elif validation and not validation.get("ok"):
            verdict = "❌ 校验未通过"
        else:
            verdict = "❌ 失败"
        note = str(item.get("error") or "")
        if not note and validation:
            warnings = validation.get("warnings") or []
            note = "；".join(str(w) for w in warnings[:2])
        note = note.replace("|", "\\|").replace("\n", " ")[:160] or "—"
        lines.append(
            f"| {name} | `{file_name}` | {duration} | {resolution} | {verdict} | {note} |"
        )
    lines.append("")
    for item in manifest.get("items") or []:
        if not isinstance(item, dict) or not item.get("ok"):
            continue
        validation = item.get("validation") or {}
        passed = [str(check.get("name")) for check in (validation.get("checks") or []) if check.get("ok")]
        if passed:
            lines.append(f"- `{item.get('file')}` 校验通过：{'、'.join(passed)}")
    first_ok = next(
        (item for item in (manifest.get("items") or []) if isinstance(item, dict) and item.get("ok")),
        None,
    )
    if first_ok and job_id:
        lines.append("")
        lines.append(
            f"输出目录：`config/video_render/output/{job_id}/` · 下载：`GET /video-render/jobs/{job_id}/videos/{first_ok.get('file')}`"
        )
    return "\n".join(lines).strip()


def looks_like_render_request(text: str) -> bool:
    return bool(_VIDEO_RENDER_INTENT_RE.search(str(text or "")))


def contains_storyboard_text(text: str) -> bool:
    raw = str(text or "")
    return (
        '"scenes"' in raw
        or "'scenes'" in raw
        or ("```json" in raw.lower() and "分镜" in raw)
    )
