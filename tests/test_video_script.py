"""视频工坊 AI 分镜生成测试：简报校验、JSON 清洗、时长拟合、合规提醒与 HTTP 接口。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core import video_render, video_script
from app.core.video_script import VideoScriptError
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
    return {"root": root}


def _enable_llm(monkeypatch, enabled=True):
    """llm_client.available 是只读 property，用临时 property 控制可用状态。"""
    state = {"available": enabled}
    monkeypatch.setattr(
        type(video_script.llm_client),
        "available",
        property(lambda self: state["available"]),
    )
    return state


def _valid_brief(**overrides):
    brief = {
        "product": "清透控油散粉",
        "brand_name": "清透研究所",
        "selling_points": "上脸即刻哑光\n控油持妆 12 小时\n不假白不卡粉",
        "audience": "夏天爱出油的通勤女生",
        "platform": "douyin",
        "aspect": "9:16",
        "duration": 30,
        "scene_count": 5,
        "tone": "高能种草",
        "offer": "第二件半价",
        "cta": "点击左下角看详情",
        "extra": "开头用反问句",
    }
    brief.update(overrides)
    return brief


def _fake_llm_answer():
    return {
        "name": "散粉控油 AI 脚本",
        "scenes": [
            {"duration": 3, "color": "#101828", "title": "夏天出油到反光？", "subtitle": "通勤两小时就花妆", "voiceover": "一到下午 T 区反光，补妆越补越厚？"},
            {"duration": 4, "color": "not-a-color", "title": "上脸即刻哑光", "subtitle": "粉质细腻不结块", "voiceover": "轻拍一层就是柔焦雾面感。"},
            {"duration": 5, "color": "#0F766E", "title": "控油持妆 12 小时", "subtitle": "通勤一整天也清爽", "voiceover": "很多用户反馈通勤一整天妆面依然清爽。"},
            {"duration": 6, "color": "#1D4ED8", "title": "不假白不卡粉", "subtitle": "黄皮也能自然提亮", "voiceover": "赶时间也能快速拍匀，不显假白。"},
            {"duration": 7, "color": "#B42318", "title": "现在下单第二件半价", "subtitle": "点击左下角查看详情", "voiceover": "现在下单第二件半价，点击左下角看详情。"},
        ],
    }


def test_generate_storyboard_cleans_and_fits_duration(monkeypatch):
    captured = {}

    def fake_chat(system, prompt, **kwargs):
        captured["system"] = system
        captured["prompt"] = prompt
        captured["kwargs"] = kwargs
        return json.dumps(_fake_llm_answer(), ensure_ascii=False)

    billed = []
    _enable_llm(monkeypatch)
    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)
    monkeypatch.setattr(video_script, "_bill", lambda owner: billed.append(owner))

    result = video_script.generate_storyboard(_valid_brief(), owner="u_1")
    assert result["ok"] is True
    assert result["scene_count"] == 5
    assert result["total_duration"] == pytest.approx(30.0)
    assert result["aspect"] == "9:16" and "抖音信息流" in result["platform"]["label"]
    storyboard = result["storyboard"]
    assert (storyboard["width"], storyboard["height"]) == (1080, 1920)
    assert storyboard["fps"] == 30 and storyboard["name"] == "散粉控油 AI 脚本"
    assert len(storyboard["scenes"]) == 5
    assert sum(scene["duration"] for scene in storyboard["scenes"]) == pytest.approx(30.0)
    assert all(1.5 <= scene["duration"] <= 8.0 for scene in storyboard["scenes"])
    # 模型返回的非法颜色按调色板兜底
    assert storyboard["scenes"][1]["color"] == video_script.COLOR_PALETTE[1]
    assert storyboard["scenes"][0]["title"] == "夏天出油到反光？"
    assert video_render.validate_storyboard(storyboard)["ok"] is True

    assert captured["kwargs"]["json_mode"] is True
    assert "清透控油散粉" in captured["prompt"]
    assert "抖音信息流" in captured["prompt"]
    assert "30 秒" in captured["prompt"]
    assert "全网最低" in captured["prompt"]  # 合规禁用词注入提示词
    assert billed == ["u_1"]
    assert result["compliance"]["total"] == 0
    assert any("投放预检" in tip for tip in result["suggestions"])


def test_generate_storyboard_compliance_and_long_hook_warning(monkeypatch):
    answer = _fake_llm_answer()
    answer["scenes"][0]["title"] = "全网最低价，销量第一"
    answer["scenes"][0]["duration"] = 12  # 会被收敛到 8 秒内；首镜时长偏长
    _enable_llm(monkeypatch)
    monkeypatch.setattr(video_script.llm_client, "chat", lambda *a, **k: json.dumps(answer, ensure_ascii=False))
    monkeypatch.setattr(video_script, "_bill", lambda owner: None)

    result = video_script.generate_storyboard(_valid_brief(duration=20, scene_count=5))
    assert result["total_duration"] == pytest.approx(20.0)
    assert result["compliance"]["total"] >= 2
    words = {hit["word"] for hit in result["compliance"]["hits"]}
    assert {"全网最低", "销量第一"} <= words
    assert any("广告法高风险词" in tip for tip in result["suggestions"])


def test_duration_fit_edge_cases():
    scenes = [{"duration": 1}, {"duration": 1}, {"duration": 1}]
    video_script._fit_durations(scenes, 24.0)
    assert sum(scene["duration"] for scene in scenes) == pytest.approx(24.0)
    assert all(scene["duration"] == 8.0 for scene in scenes)

    scenes = [{"duration": 20}, {"duration": 20}, {"duration": 20}]
    video_script._fit_durations(scenes, 4.5)
    assert sum(scene["duration"] for scene in scenes) == pytest.approx(4.5)
    assert all(scene["duration"] == 1.5 for scene in scenes)


def test_generate_storyboard_validation_errors(monkeypatch):
    _llm_state = _enable_llm(monkeypatch)
    monkeypatch.setattr(video_script, "_bill", lambda owner: None)

    with pytest.raises(VideoScriptError, match="商品 / 项目名称"):
        video_script.generate_storyboard(_valid_brief(product=" "))
    with pytest.raises(VideoScriptError, match="核心卖点"):
        video_script.generate_storyboard(_valid_brief(selling_points=["  "]))
    with pytest.raises(VideoScriptError, match="不支持的投放平台"):
        video_script.generate_storyboard(_valid_brief(platform="unknown"))
    with pytest.raises(VideoScriptError, match="不支持画幅"):
        video_script.generate_storyboard(_valid_brief(aspect="3:2"))
    with pytest.raises(VideoScriptError, match="镜头数量需在"):
        video_script.generate_storyboard(_valid_brief(scene_count=9))
    with pytest.raises(VideoScriptError, match="目标时长与镜头数不匹配"):
        video_script.generate_storyboard(_valid_brief(duration=5, scene_count=8))
    with pytest.raises(VideoScriptError, match="目标时长需在"):
        video_script.generate_storyboard(_valid_brief(duration=99))

    _llm_state["available"] = False
    with pytest.raises(VideoScriptError, match="尚未配置可用模型"):
        video_script.generate_storyboard(_valid_brief())


def test_generate_storyboard_handles_bad_model_output_and_bills(monkeypatch):
    billed = []
    _enable_llm(monkeypatch)
    monkeypatch.setattr(video_script, "_bill", lambda owner: billed.append(owner))

    monkeypatch.setattr(video_script.llm_client, "chat", lambda *a, **k: "这不是 JSON")
    with pytest.raises(VideoScriptError, match="不是合法 JSON"):
        video_script.generate_storyboard(_valid_brief(duration=15, scene_count=3), owner="u_bill")
    assert billed == ["u_bill"]  # 模型已产生用量，解析失败仍然计费

    monkeypatch.setattr(video_script.llm_client, "chat", lambda *a, **k: json.dumps({"scenes": []}))
    with pytest.raises(VideoScriptError, match="分镜为空"):
        video_script.generate_storyboard(_valid_brief(duration=15, scene_count=3))

    def raising_chat(*args, **kwargs):
        raise RuntimeError("upstream timeout")

    monkeypatch.setattr(video_script.llm_client, "chat", raising_chat)
    with pytest.raises(VideoScriptError, match="模型暂时不可用"):
        video_script.generate_storyboard(_valid_brief(duration=15, scene_count=3))


def test_generate_storyboard_http_endpoint(monkeypatch):
    fake_result = {
        "ok": True,
        "storyboard": {
            "name": "接口 AI 分镜",
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "scenes": [{"duration": 15, "color": "#101828", "title": "接口生成", "subtitle": "字幕"}],
        },
        "scene_count": 1,
        "total_duration": 15.0,
        "aspect": "9:16",
        "platform": {"id": "douyin", "label": "抖音信息流"},
        "tone": "高能种草",
        "compliance": {"hits": [], "total": 0},
        "suggestions": ["已载入编辑器"],
        "model": "test-model",
        "usage": {},
    }
    captured = {}

    def fake_generate(payload, owner=""):
        captured["payload"] = payload
        captured["owner"] = owner
        return fake_result

    monkeypatch.setattr(video_script, "generate_storyboard", fake_generate)
    with TestClient(app) as client:
        res = client.post(
            "/video-render/storyboard/generate",
            json={
                "product": "控油散粉",
                "selling_points": "哑光；持妆",
                "platform": "douyin",
                "aspect": "9:16",
                "duration": 15,
                "scene_count": 3,
                "tone": "高能种草",
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["ok"] is True and body["scene_count"] == 1
        assert captured["payload"]["product"] == "控油散粉"
        assert captured["payload"]["scene_count"] == 3

        def raising_generate(payload, owner=""):
            raise VideoScriptError("模型解析失败，请重试")

        monkeypatch.setattr(video_script, "generate_storyboard", raising_generate)
        bad = client.post("/video-render/storyboard/generate", json={"product": "x", "selling_points": "y"})
        assert bad.status_code == 400
        assert "模型解析失败" in bad.json()["detail"]
