"""素材 AI 内容质量评估测试：结果归一化、评估链路与缓存写回、非视频素材拦截。"""

import pytest

from app.core import material_ai


def test_normalize_quality_clamps_and_fills_dimensions():
    parsed = {
        "summary": "开头钩子强，但卖点堆砌",
        "content_score": 118,  # 超上限应钳到 100
        "dimensions": [
            {"key": "hook", "score": 92, "comment": "首帧痛点提问+强对比画面"},
            {"key": "selling", "score": 45, "comment": "一口气回了 5 个卖点，重点不清"},
            {"key": "unknown_dim", "score": 99, "comment": "应被丢弃"},
        ],
        "strengths": ["前3秒钩子明确", "字幕字号安全"] + [""] * 6,
        "improvements": [
            {"priority": "high", "title": "卖点收敛到 2 个", "detail": "把次要卖点移到中段"},
            {"priority": "weird", "title": "CTA 后置", "detail": "第 12 秒再出行动引导"},
        ] + [{"priority": "low", "title": f"填充{i}", "detail": ""} for i in range(8)],
    }
    result = material_ai.normalize_quality(parsed, frame_count=6, model="test-vl")
    assert result["content_score"] == 100
    assert result["grade"] == "A"
    keys = [dim["key"] for dim in result["dimensions"]]
    assert keys == [key for key, _label in material_ai.QUALITY_DIMENSIONS]
    by_key = {dim["key"]: dim for dim in result["dimensions"]}
    assert by_key["hook"]["score"] == 92
    assert by_key["copy"]["score"] == 100  # 缺失维度按总分补齐
    assert len(result["strengths"]) == 2  # 空串被过滤，上限 5
    assert len(result["improvements"]) == 6  # 上限 6
    assert result["improvements"][1]["priority"] == "medium"  # 非法优先级归一


def test_normalize_quality_derives_score_from_dimensions():
    parsed = {
        "summary": "",
        "dimensions": [
            {"key": "hook", "score": 80, "comment": ""},
            {"key": "selling", "score": 60, "comment": ""},
            {"key": "copy", "score": 70, "comment": ""},
            {"key": "visual", "score": 60, "comment": ""},
            {"key": "rhythm", "score": 80, "comment": ""},
            {"key": "cta", "score": 50, "comment": ""},
        ],
    }
    result = material_ai.normalize_quality(parsed)
    assert result["content_score"] == 67  # (80+60+70+60+80+50)/6
    assert result["grade"] == "C"


def _fake_analysis() -> dict:
    return {
        "score": 72,
        "grade": "良好",
        "probe": {"width": 1080, "height": 1920, "duration": 18.4},
        "visual": {"keyframes": [{"index": 0, "t": 0.5}, {"index": 1, "t": 9.2}]},
        "shots": {"count": 4, "avg_duration": 4.6},
        "audio": {"has_audio": True, "mean_db": -18.2, "peak_db": -1.5, "silent": False},
        "storyboard_draft": {"name": "草稿", "scenes": [{"title": "夏天出油？"}]},
    }


def test_review_content_quality_writes_cache(monkeypatch, tmp_path):
    desc = {
        "id": "u_quality1",
        "name": "hook_test.mp4",
        "source": "upload",
        "kind": "video",
        "ext": ".mp4",
        "path": tmp_path / "hook_test.mp4",
        "size_bytes": 1024,
        "created_at": "2026-12-22 10:00:00",
    }
    (tmp_path / "hook_test.mp4").write_bytes(b"fake")
    frames_dir = tmp_path / "frames" / "u_quality1"
    frames_dir.mkdir(parents=True)
    (frames_dir / "k0.jpg").write_bytes(b"frame0")
    (frames_dir / "k1.jpg").write_bytes(b"frame1")

    stored: dict[str, dict] = {}

    monkeypatch.setattr(material_ai.material_analysis, "_resolve_material", lambda _mid: desc)
    monkeypatch.setattr(material_ai.material_analysis, "FRAME_DIR", tmp_path / "frames")
    monkeypatch.setattr(
        material_ai.material_analysis,
        "analyze_material",
        lambda _mid: {"analysis": _fake_analysis()},
    )
    monkeypatch.setattr(
        material_ai.material_analysis,
        "_store_cached_analysis",
        lambda mid, _desc, analysis: stored.update({mid: analysis}),
    )
    monkeypatch.setattr(
        material_ai.material_analysis,
        "get_material",
        lambda _mid: {"material": {"id": "u_quality1", "content_score": 78}},
    )

    raw = (
        '{"summary":"钩子强卖点散","content_score":78,"grade":"B",'
        '"dimensions":[{"key":"hook","score":88,"comment":"首帧提问+对比"},'
        '{"key":"selling","score":58,"comment":"卖点堆 5 个"}],'
        '"strengths":["前3秒抓人"],"improvements":[{"priority":"high","title":"卖点收敛","detail":"保留2个"}]}'
    )
    captured: dict[str, object] = {}

    def fake_vision(frames, prompt_text, *, owner=""):
        captured["frames"] = frames
        captured["prompt"] = prompt_text
        return raw, {"total_tokens": 800}, "test-vl"

    monkeypatch.setattr(material_ai, "_call_vision_review", fake_vision)

    result = material_ai.review_content_quality("u_quality1", owner="")
    assert result["ok"] is True
    assert result["model"] == "test-vl"
    quality = result["ai_quality"]
    assert quality["content_score"] == 78
    assert quality["grade"] == "B"
    assert quality["improvements"][0]["priority"] == "high"
    # 帧与提示词：带上了两帧与内容维度说明
    assert len(captured["frames"]) == 2
    assert "开头钩子" in captured["prompt"]
    assert "转化引导" in captured["prompt"]
    # 结果写回分析缓存（ai_quality 键）
    assert stored["u_quality1"]["ai_quality"]["content_score"] == 78


def test_review_content_quality_rejects_image(monkeypatch):
    monkeypatch.setattr(
        material_ai.material_analysis,
        "_resolve_material",
        lambda _mid: {"id": "u_img", "kind": "image", "source": "upload"},
    )
    with pytest.raises(material_ai.MaterialAIError, match="仅支持视频"):
        material_ai.review_content_quality("u_img")
