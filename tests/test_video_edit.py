"""拍摄脚本、真实素材粗剪（起点/倍速/原声）与视频质量检测测试。"""

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.core import video_edit, video_quality, video_render, video_script, video_studio
from app.core.video_edit import VideoEditError
from app.main import app


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    root = tmp_path / "video_render"
    storyboards = root / "storyboards"
    assets = root / "assets"
    output = root / "output"
    for folder in (storyboards, assets, output):
        folder.mkdir(parents=True)
    monkeypatch.setattr(video_render, "RENDER_ROOT", root)
    monkeypatch.setattr(video_render, "STORYBOARD_DIR", storyboards)
    monkeypatch.setattr(video_render, "ASSET_DIR", assets)
    monkeypatch.setattr(video_render, "OUTPUT_DIR", output)
    monkeypatch.setattr(video_render, "_TTS_STATUS_CACHE", None)
    video_edit._MATERIAL_CACHE.clear()
    video_quality._FRAME_STATS_CACHE.clear()
    video_quality._PROBE_CACHE.clear()
    video_quality._AUDIO_CACHE.clear()
    for name in ("VIDEO_TTS_API_BASE", "VIDEO_TTS_API_KEY", "VIDEO_TTS_MODEL", "VIDEO_TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)
    return {"root": root, "assets": assets, "output": output}


def _make_video(path: Path, *, seconds: float = 4.0, color: str = "0x3366CC", audio: bool = True) -> Path:
    args = [
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=320x240:d={seconds}:r=25",
    ]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    args += [str(path)]
    result = video_render._run_ffmpeg(args, timeout=40)
    assert result is not None and result.returncode == 0, getattr(result, "stderr", "")
    return path


def _make_image(path: Path, color: tuple[int, int, int], stripe: tuple[int, int, int]) -> None:
    image = Image.new("RGB", (1080, 1920), color)
    draw = ImageDraw.Draw(image)
    for i in range(0, 1080, 90):
        draw.rectangle([i, 0, i + 40, 1920], fill=stripe if (i // 90) % 2 else (250, 250, 250))
    draw.ellipse([240, 520, 840, 1120], fill=(20, 20, 30), outline=(255, 220, 40), width=18)
    image.save(path, "JPEG", quality=92)


def _wav_bytes(seconds: float = 1.0) -> bytes:
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        # 用低频方波而不是全 0，确保音频探测为有效音轨
        frames = b"".join(b"\x10\x20" if (i // 120) % 2 else b"\x00\x00" for i in range(int(8000 * seconds)))
        handle.writeframes(frames)
    return buffer.getvalue()


def _script_meta():
    return {
        "theme": "清透控油散粉",
        "goal": "夏天通勤场景种草，点击下方链接购买",
        "audience": "夏天通勤女生",
        "selling_points": "哑光控油；粉质细腻不结块；第二件半价",
        "hook": "下午 T 区反光怎么办？",
        "cta": "点击左下角查看详情",
        "shooting_notes": "竖屏拍摄，主体居中，字幕避开底部与右侧互动区",
    }


def _good_storyboard(image_names: list[str]):
    scenes = []
    durations = [2.5, 3.1, 2.4]
    titles = ["夏天出油到反光？", "上脸即刻哑光", "第二件半价，点击左下角"]
    subtitles = ["通勤两小时就花妆", "粉质细腻不结块", "现在下单更划算"]
    voiceovers = ["一到下午 T 区反光，补妆越补越厚？", "轻拍一层就是柔焦雾面感，粉质细腻不结块。", "现在下单第二件半价，点击左下角查看详情。"]
    for index, name in enumerate(image_names):
        scenes.append(
            {
                "duration": durations[index],
                "image": name,
                "title": titles[index],
                "subtitle": subtitles[index],
                "voiceover": voiceovers[index],
                "transition": "fade",
                "shot_type": ("特写", "近景", "中景")[index],
                "camera_move": ("推近", "固定", "横移")[index],
                "visual": ("模特对镜展示 T 区反光", "手指轻拍散粉上脸近景", "产品与价格利益点同框")[index],
                "action": ("指着额头出油处", "轻拍面部定妆", "举起产品并指向左下角")[index],
                "material_hint": ("产品特写", "上脸试用", "活动展示")[index],
            }
        )
    return {
        "name": "散粉自拍素材脚本",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "script": _script_meta(),
        "tts": {"voice": "MMicrosoft Huihui Desktop@lively", "rate": 0},
        "brand": {
            "watermark_text": "清透研究所",
            "disclaimer": "效果因人而异",
            "outro": {
                "title": "清透研究所",
                "subtitle": "点击关注不迷路",
                "voiceover": "关注清透研究所，了解更多。",
                "duration": 2,
                "color": "#0F766E",
            },
        },
        "scenes": scenes,
    }


def _plain_storyboard():
    return {
        "name": "纯色模板",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {"duration": 5, "color": "#101828", "title": "新品上市", "subtitle": ""},
            {"duration": 5, "color": "#1D4ED8", "title": "欢迎了解", "subtitle": ""},
        ],
    }


def _fake_tts():
    return {
        "available": True,
        "provider": "windows_sapi",
        "voices": [
            {
                "id": "MMicrosoft Huihui Desktop@lively",
                "name": "Microsoft Huihui Desktop",
                "label": "慧慧 · 活泼女声",
                "gender": "Female",
                "style": "活泼",
                "variant": "lively",
            }
        ],
        "default_voice": "MMicrosoft Huihui Desktop@lively",
    }


def test_clean_storyboard_adds_script_fields_with_defaults():
    raw = {
        "name": "散粉脚本",
        "script": {"theme": "清透控油散粉", "audience": "通勤女生"},
        "scenes": [
            {"duration": 3, "color": "#101828", "title": "下午反光怎么办？", "subtitle": "通勤两小时", "voiceover": "一到下午就反光？"},
            {"duration": 3, "color": "#0F766E", "title": "轻拍哑光", "subtitle": "点击左下角", "voiceover": "轻拍一层就哑光。"},
        ],
    }
    storyboard = video_script._clean_storyboard(
        raw,
        product="散粉",
        scene_count=2,
        target_duration=6,
        aspect="9:16",
        selling_points="哑光控油；不假白",
        tone="高能种草",
    )
    assert storyboard["script"]["theme"] == "清透控油散粉"
    assert storyboard["script"]["audience"] == "通勤女生"
    assert storyboard["script"]["selling_points"] == "哑光控油；不假白"
    assert storyboard["script"]["hook"]
    assert storyboard["script"]["cta"]
    for scene in storyboard["scenes"]:
        assert scene["shot_type"] and scene["camera_move"]
        assert scene["visual"] and scene["action"] and scene["material_hint"]


def test_validate_preserves_script_and_edit_fields(_dirs):
    clip = _make_video(_dirs["assets"] / "clip.mp4", seconds=4, audio=True)
    storyboard = {
        "name": "剪辑字段校验",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "script": _script_meta(),
        "scenes": [
            {
                "duration": 1.5,
                "video": clip.name,
                "trim_start": 1.0,
                "speed": 1.5,
                "source_volume": 0.3,
                "title": "标题",
                "subtitle": "字幕",
                "voiceover": "口播",
                "shot_type": "特写",
                "camera_move": "推近",
                "visual": "产品特写",
                "action": "手部展示",
                "material_hint": "产品特写",
            }
        ],
    }
    checked = video_render.validate_storyboard(storyboard)
    assert checked["ok"], checked["errors"]
    same = checked["storyboard"]["scenes"][0]
    assert same["trim_start"] == 1.0 and same["speed"] == 1.5 and same["source_volume"] == 0.3
    assert same["shot_type"] == "特写" and same["visual"] == "产品特写"
    assert checked["storyboard"]["script"]["theme"] == "清透控油散粉"
    source = video_render._source_storyboard(checked["storyboard"])
    assert source["script"]["audience"] == "夏天通勤女生"
    assert source["scenes"][0]["trim_start"] == 1.0
    assert source["scenes"][0]["material_hint"] == "产品特写"
    public = video_render.storyboard_summary(checked["storyboard"])
    assert public["script"]["theme"] == "清透控油散粉"
    assert public["scenes"][0]["trim_start"] == 1.0

    bad_speed = {
        **storyboard,
        "scenes": [{**storyboard["scenes"][0], "speed": 3.5}],
    }
    assert video_render.validate_storyboard(bad_speed)["ok"] is False
    bad_trim = {
        **storyboard,
        "scenes": [{**storyboard["scenes"][0], "trim_start": -1}],
    }
    assert video_render.validate_storyboard(bad_trim)["ok"] is False


def test_validate_warns_when_source_audio_missing(_dirs):
    silent = _make_video(_dirs["assets"] / "silent.mp4", seconds=2, audio=False)
    storyboard = {
        "name": "无声素材",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "duration": 1.5,
                "video": silent.name,
                "source_volume": 0.4,
                "title": "标题",
            }
        ],
    }
    checked = video_render.validate_storyboard(storyboard)
    assert checked["ok"]
    assert checked["storyboard"]["scenes"][0]["source_volume"] == 0.0
    assert any("没有音轨" in item for item in checked["warnings"])


def test_render_applies_trim_speed_and_source_audio(_dirs):
    clip = _make_video(_dirs["assets"] / "clip.mp4", seconds=4, audio=True)
    storyboard = {
        "name": "真实粗剪渲染",
        "width": 540,
        "height": 960,
        "fps": 15,
        "scenes": [
            {
                "duration": 1.0,
                "video": clip.name,
                "trim_start": 1.0,
                "speed": 1.5,
                "source_volume": 0.5,
                "title": "实拍素材",
                "subtitle": "起点 1s · 1.5 倍速 · 保留原声",
                "transition": "fade",
            }
        ],
    }
    manifest = video_render.render_single(storyboard)
    assert manifest["summary"]["ok"] == 1, manifest
    item = manifest["items"][0]
    assert item["ok"] is True
    output = Path(manifest["output_dir"]) / item["file"]
    if not output.is_absolute():
        output = video_render.OUTPUT_DIR / manifest["output_dir"] / item["file"]
    assert output.is_file()
    probe = video_render.probe_video(output)
    assert probe["ok"] and probe["has_audio"]
    assert 0.8 <= float(probe["duration"]) <= 1.35
    mean_db, _peak_db = video_render._audio_levels(output)
    assert mean_db is not None and float(mean_db) > -60


def test_auto_edit_matches_script_scenes_to_self_shot_materials(_dirs, monkeypatch):
    clip_a = _make_video(_dirs["assets"] / "产品特写_主镜头.mp4", seconds=4, color="0x2266AA", audio=True)
    clip_b = _make_video(_dirs["assets"] / "上脸试用_近景.mp4", seconds=2.4, color="0xAA4422", audio=False)
    video_studio.save_asset_stream("轻快bgm.wav", io.BytesIO(_wav_bytes()))
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts())
    storyboard = {
        "name": "散粉粗剪",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "duration": 2.5,
                "color": "#101828",
                "title": "下午出油怎么办？",
                "subtitle": "通勤两小时就花妆",
                "voiceover": "下午 T 区反光怎么办？",
                "material_hint": "产品特写",
            },
            {
                "duration": 2.0,
                "color": "#0F766E",
                "title": "轻拍即刻哑光",
                "subtitle": "粉质细腻不结块",
                "voiceover": "轻拍一层就是柔焦雾面感。",
                "material_hint": "上脸试用",
            },
            {
                "duration": 1.5,
                "color": "#1D4ED8",
                "title": "第二件半价",
                "subtitle": "点击左下角查看详情",
                "material_hint": "活动展示",
            },
        ],
    }
    result = video_edit.auto_edit(
        {
            "storyboard": storyboard,
            "materials": ["上脸试用_近景.mp4", "产品特写_主镜头.mp4"],
            "platform": "douyin",
            "brand_id": "none",
            "voice": "auto",
            "bgm": "auto",
            "auto_render": False,
        }
    )
    assert result["ok"] is True
    scenes = result["storyboard"]["scenes"]
    assert len(scenes) == 3
    for scene in scenes:
        assert scene["video"] in {clip_a.name, clip_b.name}
        assert 0.5 <= scene["speed"] <= 2.0
        assert scene["trim_start"] >= 0
        assert "color" not in scene and "image" not in scene
        assert scene["shot_type"] and scene["visual"] and scene["action"] and scene["material_hint"]
    assert result["plan"][0]["material"] == "产品特写_主镜头.mp4"
    assert result["plan"][1]["material"] == "上脸试用_近景.mp4"
    assert result["storyboard"]["script"]["theme"] == "散粉粗剪"
    assert result["storyboard"]["script"]["cta"]
    assert "tts" in result["storyboard"] and result["storyboard"]["tts"]["voice"]
    assert result["storyboard"]["bgm"]["path"] == "轻快bgm.wav"
    steps = {step["key"]: step for step in result["steps"]}
    assert steps["analyze"]["status"] == "done" and "可用镜头窗口" in steps["analyze"]["detail"]
    assert steps["cut"]["status"] == "done"
    assert steps["quality"]["status"] == "done"
    assert result["quality"]["ok"] is True
    assert [d["key"] for d in result["quality"]["dimensions"]] == [
        "script",
        "hook",
        "pacing",
        "visual",
        "audio",
        "copy",
        "conversion",
        "compliance",
    ]
    assert result["preflight"]["publishable"] is True
    assert result["job"] is None


def test_auto_edit_validation_errors(_dirs):
    with pytest.raises(VideoEditError, match="拍摄脚本"):
        video_edit.auto_edit({})
    with pytest.raises(VideoEditError, match="没有镜头"):
        video_edit.auto_edit({"storyboard": {"name": "空", "scenes": []}})
    _make_image(_dirs["assets"] / "pic.jpg", (30, 80, 160), (240, 200, 60))
    with pytest.raises(VideoEditError, match="不是视频素材"):
        video_edit.auto_edit(
            {"storyboard": _plain_storyboard(), "materials": ["pic.jpg"]}
        )
    with pytest.raises(VideoEditError, match="找不到视频素材"):
        video_edit.auto_edit(
            {"storyboard": _plain_storyboard(), "materials": ["missing.mp4"]}
        )


def test_quality_report_distinguishes_good_and_poor_videos(_dirs, monkeypatch):
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts())
    names = []
    for index, colors in enumerate(
        [((30, 80, 160), (240, 200, 60)), ((170, 60, 40), (250, 240, 230)), ((30, 130, 100), (250, 220, 50))]
    ):
        name = f"实拍素材_{index + 1}.jpg"
        _make_image(_dirs["assets"] / name, colors[0], colors[1])
        names.append(name)
    video_studio.save_asset_stream("轻快bgm.wav", io.BytesIO(_wav_bytes()))
    good = _good_storyboard(names)
    good["bgm"] = {"path": "轻快bgm.wav", "volume": 0.14}
    result = video_studio.preflight_storyboard(good, platform="douyin")
    assert result["ok"] and result["publishable"]
    quality = result["quality"]
    assert quality["ok"] and quality["score"] >= 82, quality
    dims = {item["key"]: item for item in quality["dimensions"]}
    assert dims["script"]["score"] >= 90
    assert dims["visual"]["score"] >= 75 and "实拍素材占比 100%" in dims["visual"]["detail"]
    assert dims["audio"]["score"] >= 85 and "有 BGM" in dims["audio"]["detail"]
    assert dims["conversion"]["score"] >= 85
    assert quality["grade"] in {"A", "B"}
    assert quality["top_actions"] and quality["metrics"]["footage_ratio"] == 1.0
    assert "综合" in quality["summary"]

    poor = video_studio.preflight_storyboard(_plain_storyboard(), platform="douyin")["quality"]
    assert poor["score"] <= 72
    assert {item["key"]: item["score"] for item in poor["dimensions"]}["visual"] <= 58
    assert any("纯色模板" in issue["text"] for issue in poor["issues"])
    assert any("拍摄脚本信息不完整" in issue["text"] for issue in poor["issues"])
    assert any("没有口播" in issue["text"] for issue in poor["issues"])

    bad_copy = _good_storyboard(names)
    bad_copy["scenes"][0]["title"] = "全网最低价，100% 有效"
    bad_copy["bgm"] = {"path": "轻快bgm.wav", "volume": 0.14}
    hits_quality = video_studio.preflight_storyboard(bad_copy, platform="douyin")["quality"]
    assert hits_quality["score"] <= 59
    assert any(issue["dimension"] == "compliance" and issue["severity"] == "error" for issue in hits_quality["issues"])


def test_quality_reports_loop_risk_and_low_resolution(_dirs):
    short = _make_video(_dirs["assets"] / "short.mp4", seconds=1.2, audio=False)
    storyboard = {
        "name": "素材不足风险",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "duration": 3.0,
                "video": short.name,
                "trim_start": 0,
                "speed": 1.0,
                "title": "标题",
                "subtitle": "字幕",
            }
        ],
    }
    quality = video_quality.evaluate_storyboard(storyboard, platform="douyin")
    assert quality["ok"] is True
    visual = {item["key"]: item for item in quality["dimensions"]}["visual"]
    assert visual["score"] < 70
    assert any("循环播放" in issue["text"] or "分辨率" in issue["text"] for issue in quality["issues"])


def test_quality_check_rendered_job_and_http(_dirs, monkeypatch):
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts())
    name = "实拍画面.jpg"
    _make_image(_dirs["assets"] / name, (30, 80, 160), (240, 200, 60))
    storyboard = {
        "name": "成片检测",
        "width": 540,
        "height": 960,
        "fps": 15,
        "script": _script_meta(),
        "scenes": [
            {
                "duration": 1.2,
                "image": name,
                "title": "夏天出油怎么办？",
                "subtitle": "通勤两小时就花妆",
                "shot_type": "特写",
                "camera_move": "推近",
                "visual": "模特展示 T 区反光",
                "action": "指着额头",
                "material_hint": "产品特写",
            },
            {
                "duration": 1.2,
                "image": name,
                "title": "轻拍即刻哑光",
                "subtitle": "点击左下角查看详情",
                "shot_type": "近景",
                "camera_move": "固定",
                "visual": "上脸试用",
                "action": "轻拍面部",
                "material_hint": "上脸试用",
            },
        ],
    }
    manifest = video_render.render_single(storyboard)
    assert manifest["summary"]["ok"] == 1, manifest["items"][0].get("error")
    job_id = manifest["job_id"]
    rendered = video_quality.evaluate_rendered_job(job_id)
    assert rendered["ok"] and rendered["mode"] == "rendered"
    assert rendered["actual"]["score"] > 0
    assert rendered["storyboard_quality"]["ok"] is True
    assert rendered["dimensions"] and rendered["metrics"]["duration"] > 0
    assert isinstance(rendered["summary"], str) and "综合" in rendered["summary"]

    with TestClient(app) as client:
        res = client.post("/video-render/quality-check", json={"job_id": job_id})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["mode"] == "rendered" and body["score"] == rendered["score"]

        res = client.post(
            "/video-render/quality-check", json={"storyboard": storyboard, "platform": "douyin"}
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["mode"] == "storyboard" and body["dimensions"]
        assert body["preflight"]["ok"] is True

        bad = client.post("/video-render/quality-check", json={"job_id": "vr_missing"})
        assert bad.status_code == 400 and "不存在" in bad.json()["detail"]

        fake_edit = {
            "ok": True,
            "storyboard": storyboard,
            "plan": [],
            "materials": [],
            "steps": [],
            "automation": {},
            "preflight": {"ok": True},
            "quality": {"ok": True, "score": 88},
            "job": None,
            "suggestions": [],
            "error": "",
        }
        monkeypatch.setattr(video_edit, "auto_edit", lambda payload: fake_edit)
        res = client.post(
            "/video-render/auto-edit",
            json={"storyboard": storyboard, "materials": [], "auto_render": False},
        )
        assert res.status_code == 200, res.text
        assert res.json()["quality"]["score"] == 88

        def raising_edit(payload):
            raise VideoEditError("素材库还没有视频素材")

        monkeypatch.setattr(video_edit, "auto_edit", raising_edit)
        res = client.post("/video-render/auto-edit", json={"storyboard": storyboard})
        assert res.status_code == 400 and "没有视频素材" in res.json()["detail"]
