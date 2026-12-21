"""本地短视频解析：时长限制、关键帧抽取、视频读取模型与计费 usage。"""

from __future__ import annotations

import io
import subprocess
from types import SimpleNamespace

import imageio_ffmpeg
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.main as main_module
from app.core import attachments, video_reader
from app.core.video_reader import (
    MAX_VIDEO_DURATION_SEC,
    VideoError,
    VideoInfo,
    analyze_video,
    probe_video,
)


def _make_video(path, duration: int = 2) -> None:
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [
            ff,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x240:rate=10:duration={duration}",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def _fake_profile() -> dict:
    return {
        "name": "视频模型",
        "base_url": "https://example.com/v1",
        "api_key": "test-key",
        "model": "video-x",
        "timeout_sec": 30,
        "credit_weight": 2.0,
    }


def test_probe_and_extract_frames_from_local_video(tmp_path):
    path = tmp_path / "demo.mp4"
    _make_video(path, duration=2)

    info = probe_video(path)
    assert info.duration == pytest.approx(2.0, abs=0.5)
    assert (info.width, info.height) == (320, 240)
    assert not info.has_audio

    frames = video_reader._extract_frames(path, info.duration)
    assert 2 <= len(frames) <= video_reader.MAX_VIDEO_FRAMES
    timestamps = [timestamp for timestamp, _ in frames]
    assert timestamps == sorted(timestamps)
    assert all(0 <= timestamp <= info.duration for timestamp in timestamps)
    for _, jpeg in frames:
        assert jpeg.startswith(b"\xff\xd8")
        with Image.open(io.BytesIO(jpeg)) as image:
            assert image.width <= video_reader.VIDEO_FRAME_MAX_WIDTH


def test_frame_timestamps_cover_hook_for_long_video():
    stamps = video_reader._frame_timestamps(130.0)
    assert len(stamps) == video_reader.MAX_VIDEO_FRAMES
    assert stamps == sorted(stamps)
    assert stamps[0] == 0.0
    assert stamps[1] == pytest.approx(3.0, abs=0.01)
    assert all(0 <= value < 130.0 for value in stamps)
    assert stamps[-1] > 120.0

    short = video_reader._frame_timestamps(2.0)
    assert short[0] == 0.0
    assert len(short) == video_reader.MAX_VIDEO_FRAMES
    assert short == sorted(short)


def test_extracted_frames_have_timestamp_badge():
    base = Image.new("RGB", (320, 240), "white")
    annotated = video_reader._annotate_timestamp(base.copy(), 65.0)
    # 左上角时间标签会覆盖成深色半透明底，其余区域保持白色
    r, g, b = annotated.getpixel((12, 12))
    assert r < 120 and g < 120 and b < 120
    assert annotated.getpixel((300, 220)) == (255, 255, 255)
    assert annotated.size == (320, 240)


def test_analyze_video_rejects_video_over_150_seconds(monkeypatch, tmp_path):
    path = tmp_path / "long.mp4"
    path.write_bytes(b"not-a-real-video")
    monkeypatch.setattr(
        video_reader,
        "probe_video",
        lambda _path: VideoInfo(duration=MAX_VIDEO_DURATION_SEC + 1),
    )
    with pytest.raises(VideoError, match="超过 2 分 30 秒限制"):
        analyze_video("long.mp4", path)


def test_analyze_video_allows_between_2_and_2_5_minutes(monkeypatch, tmp_path):
    # 2 分钟是用户侧提示/预检限制；后端兜底允许到 2 分 30 秒，兼容浏览器无法准确读时长等场景
    path = tmp_path / "mid.mp4"
    path.write_bytes(b"not-a-real-video")
    monkeypatch.setattr(
        video_reader,
        "probe_video",
        lambda _path: VideoInfo(duration=130.0, width=320, height=240),
    )
    monkeypatch.setattr(
        video_reader,
        "_extract_frames",
        lambda _path, _duration: [(65.0, b"\xff\xd8\xff\xd9")],
    )
    monkeypatch.setattr(
        video_reader,
        "_analyze_with_model",
        lambda frames, usage_sink=None, **_kwargs: ("画面内容", "视频模型", "video-x"),
    )
    result = analyze_video("mid.mp4", path)
    assert result["kind"] == "video"
    assert result["video"]["duration_sec"] == 130.0
    assert result["video"]["duration_text"] == "02:10"


def test_analyze_video_calls_video_model_and_collects_usage(monkeypatch, tmp_path):
    path = tmp_path / "clip.mp4"
    _make_video(path, duration=2)
    captured: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="画面：蓝色测试条；字幕：限时特惠；结尾引导点击下方链接。"
                        )
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=1_200, completion_tokens=300, total_tokens=1_500
                ),
            )

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    settings = SimpleNamespace(
        llm_video_profile="视频模型",
        llm_vision_profile="",
        llm_models=[_fake_profile()],
        llm_active_model="视频模型",
        llm_model="video-x",
        llm_base_url="https://example.com/v1",
        llm_api_key="test-key",
        llm_timeout_sec=30,
        llm_configured=True,
        vision_model="",
        vision_base_url="",
        vision_api_key="",
        vision_timeout_sec=60,
    )
    monkeypatch.setattr(video_reader, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(video_reader, "get_settings", lambda: settings)

    sink: dict = {}
    result = analyze_video(
        "clip.mp4",
        path,
        usage_sink=sink,
        question="这个视频的开头钩子和卖点是什么？",
        conversation_context="用户：我在分析一条美妆投放素材\n助手：请上传视频",
    )

    assert result["kind"] == "video"
    assert result["video"]["duration_sec"] == pytest.approx(2.0, abs=0.5)
    content = captured[0]["messages"][0]["content"]
    prompt_text = content[0]["text"]
    assert "这个视频的开头钩子和卖点是什么？" in prompt_text
    assert "我在分析一条美妆投放素材" in prompt_text
    assert "请按照用户的对话意图进行视觉理解" in prompt_text
    assert result["video"]["frame_count"] == (len(content) - 1) // 2
    assert result["video"]["model"] == "视频模型"
    assert result["video"]["model_id"] == "video-x"
    assert "视频时长：00:02" in result["text"]
    assert "关键帧" in result["text"]
    assert "限时特惠" in result["text"]
    assert captured[0]["model"] == "video-x"
    assert captured[0]["max_tokens"] == 3000

    images = [item for item in content if item.get("type") == "image_url"]
    assert len(images) == result["video"]["frame_count"]
    assert images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    assert sink == {
        "prompt_tokens": 1_200,
        "completion_tokens": 300,
        "total_tokens": 1_500,
        "model": "视频模型",
        "model_id": "video-x",
        "weight": 2.0,
    }


def test_parse_video_file_registers_video_attachment_and_context(tmp_path, monkeypatch):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"fake")
    monkeypatch.setattr(
        attachments,
        "analyze_video",
        lambda filename, _path, usage_sink=None, **_kwargs: {
            "kind": "video",
            "columns": [],
            "rows": [],
            "row_count": 0,
            "text": f"视频文件：{filename}\n【视频识别结果】\n画面内容",
            "truncated": False,
            "video": {"duration_sec": 2.0, "duration_text": "00:02", "frame_count": 3},
        },
    )
    attachments.clear()
    record = attachments.parse_video_file("clip.mp4", path, 4, owner_id="u1")
    assert record["kind"] == "video"
    assert record["video"]["duration_text"] == "00:02"
    context, names = attachments.build_attachment_context([record["file_id"]], owner_id="u1")
    assert names == ["clip.mp4"]
    assert "（video）" in context
    assert "画面内容" in context
    attachments.clear()


def test_analyze_video_wraps_upstream_model_failure(monkeypatch, tmp_path):
    class FailingCompletions:
        def create(self, **kwargs):
            raise RuntimeError("upstream 502")

    class FailingOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FailingCompletions())

    settings = SimpleNamespace(
        llm_video_profile="视频模型",
        llm_vision_profile="",
        llm_models=[_fake_profile()],
        llm_active_model="视频模型",
        llm_model="video-x",
        llm_base_url="https://example.com/v1",
        llm_api_key="test-key",
        llm_timeout_sec=30,
        llm_configured=True,
        vision_model="",
        vision_base_url="",
        vision_api_key="",
        vision_timeout_sec=60,
    )
    monkeypatch.setattr(video_reader, "OpenAI", FailingOpenAI)
    monkeypatch.setattr(video_reader, "get_settings", lambda: settings)
    monkeypatch.setattr(
        video_reader,
        "probe_video",
        lambda _path: VideoInfo(duration=5.0, width=320, height=240),
    )
    monkeypatch.setattr(
        video_reader,
        "_extract_frames",
        lambda _path, _duration: [(1.0, b"\xff\xd8\xff\xd9")],
    )
    sink: dict = {}
    with pytest.raises(VideoError, match="视频读取模型调用失败"):
        analyze_video("clip.mp4", tmp_path / "clip.mp4", usage_sink=sink)
    assert sink == {}


def test_parse_file_endpoint_rejects_unconfigured_video_model(monkeypatch):
    monkeypatch.setattr(main_module, "video_model_profile", lambda _settings: None)
    client = TestClient(main_module.app)
    response = client.post(
        "/files/parse",
        files={"file": ("clip.mp4", b"fake-video-bytes", "video/mp4")},
    )
    assert response.status_code == 400
    assert "未配置视频读取模型" in response.json()["detail"]


def test_parse_file_endpoint_streams_video_deletes_temp_and_charges(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from app.config import get_settings
    from app.core import auth, credits

    get_settings.cache_clear()
    auth.clear()
    credits.clear()
    captured: dict = {}
    try:
        profile = _fake_profile()

        def fake_parse_video_file(
            filename,
            path,
            size,
            owner_id="",
            usage_sink=None,
            question="",
            conversation_context="",
        ):
            captured["path"] = path
            captured["content"] = path.read_bytes()
            captured["owner_id"] = owner_id
            captured["question"] = question
            captured["conversation_context"] = conversation_context
            if usage_sink is not None:
                usage_sink.update(
                    {
                        "prompt_tokens": 1_200,
                        "completion_tokens": 300,
                        "total_tokens": 1_500,
                        "model": "视频模型",
                        "model_id": "video-x",
                        "weight": 2.0,
                    }
                )
            return {
                "file_id": "f_video_001",
                "filename": filename,
                "size": size,
                "owner_id": owner_id,
                "created_at": "2026-12-21T10:00:00",
                "kind": "video",
                "columns": [],
                "rows": [],
                "row_count": 0,
                "text": f"视频文件：{filename}\n【视频识别结果】\n测试内容",
                "truncated": False,
                "video": {
                    "duration_sec": 2.0,
                    "duration_text": "00:02",
                    "frame_count": 3,
                },
            }

        monkeypatch.setattr(main_module, "video_model_profile", lambda _settings: profile)
        monkeypatch.setattr(main_module, "parse_video_file", fake_parse_video_file)
        rich = auth.create_user("vid_rich", "abc12345", "user")
        credits.grant(rich.id, 10, operator_id="boss", operator_name="boss")
        client = TestClient(main_module.app)
        captcha = client.get("/auth/captcha").json()
        code = auth._captchas[captcha["captcha_id"]]["code"]
        login = client.post(
            "/auth/login",
            json={
                "username": "vid_rich",
                "password": "abc12345",
                "captcha_id": captcha["captcha_id"],
                "captcha_code": code,
            },
        )
        assert login.status_code == 200, login.text
        headers = {"X-Auth-Token": login.json()["token"]}

        response = client.post(
            "/files/parse",
            files={"file": ("clip.mp4", b"fake-video-payload", "video/mp4")},
            data={
                "question": "这个视频讲了什么，钩子是什么？",
                "conversation_context": "用户：帮我看下这条投放素材",
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["kind"] == "video"
        assert payload["video"]["duration_text"] == "00:02"
        assert captured["content"] == b"fake-video-payload"
        assert captured["owner_id"] == rich.id
        assert captured["question"] == "这个视频讲了什么，钩子是什么？"
        assert captured["conversation_context"] == "用户：帮我看下这条投放素材"
        assert not captured["path"].exists()

        credit = payload["credit"]
        assert credit["charged_tokens"] == 3_000
        assert credit["charged_credits"] == 0.3
        logs = credits.list_logs(rich.id)
        assert logs[0]["kind"] == "deduct"
        assert logs[0]["request_id"].startswith("video_")
        assert "视频解析消耗 3,000 tokens" in logs[0]["note"]
    finally:
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
        auth.clear()
        credits.clear()
        get_settings.cache_clear()
