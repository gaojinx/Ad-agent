"""视频工坊测试：预检、合规扫描、TTS 配音、模板保存/占位符、变量矩阵与多尺寸渲染。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core import video_render, video_studio
from app.core.video_render import VideoRenderError
from app.main import app

TINY = {"width": 180, "height": 320, "fps": 15}


@pytest.fixture(autouse=True)
def _studio_dirs(tmp_path, monkeypatch):
    """渲染/素材/分镜全部写到临时目录，并关闭外部 TTS 环境变量。"""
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
    for env in ("VIDEO_TTS_API_BASE", "VIDEO_TTS_API_KEY", "VIDEO_TTS_MODEL", "VIDEO_TTS_VOICE"):
        monkeypatch.delenv(env, raising=False)
    return {"root": root, "storyboards": storyboards, "assets": assets, "output": output}


def _vertical_storyboard(name: str = "工坊竖版", **extra):
    """1080x1920 / 30fps / 3 镜 × 2s = 6s，满足抖音信息流规格。"""
    storyboard = {
        "name": name,
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {"duration": 2.0, "color": "#101828", "title": "夏天出油到反光？", "subtitle": "3 秒看懂油皮救星"},
            {"duration": 2.0, "color": "#0F766E", "title": "控油 12 小时", "subtitle": "实测通勤一整天"},
            {"duration": 2.0, "color": "#1D4ED8", "title": "现在下单更划算", "subtitle": "点左下角看详情"},
        ],
    }
    storyboard.update(extra)
    return storyboard


def _tiny_storyboard(name: str = "小分镜", **extra):
    storyboard = {
        "name": name,
        **TINY,
        "scenes": [
            {"duration": 0.5, "color": "#101828", "title": "清爽控油", "subtitle": "12 小时不拔干"},
            {"duration": 0.5, "color": "#0F766E", "title": "换季也稳", "subtitle": "一罐搞定"},
        ],
    }
    storyboard.update(extra)
    return storyboard


# ---------------------------------------------------------------- 平台与合规
def test_platform_presets_and_errors():
    platforms = video_studio.list_platforms()
    ids = {item["id"] for item in platforms}
    assert {"douyin", "qianchuan", "tencent", "kuaishou", "generic"} <= ids
    douyin = video_studio.get_platform("douyin")
    assert (douyin["width"], douyin["height"]) == (1080, 1920)
    assert douyin["safe_area"]["bottom"] > 0
    copied = video_studio.list_platforms()[0]
    copied["safe_area"]["top"] = 9
    assert video_studio.get_platform("douyin")["safe_area"]["top"] != 9
    with pytest.raises(VideoRenderError, match="不支持的投放平台"):
        video_studio.get_platform("unknown-media")


def test_scan_compliance_hits_named_fields():
    storyboard = {
        "name": "全网最低价专场",
        "scenes": [
            {
                "title": "销量第一的控油神器",
                "subtitle": "温和不刺激",
                "voiceover": "错过不再，最后一天，无效退款",
            },
            {"title": "普通标题", "subtitle": "普通字幕"},
        ],
    }
    hits = video_studio.scan_compliance(storyboard)
    words = {hit["word"] for hit in hits}
    assert {"全网最低", "销量第一", "最后一天", "无效退款"} <= words
    fields = {(hit["scene"], hit["field"]) for hit in hits}
    assert (1, "title") in fields and (1, "voiceover") in fields
    assert (None, "name") in fields
    assert any(hit["category"] == "诱导性用语" for hit in hits)
    assert all(hit["advice"] for hit in hits)
    assert video_studio.scan_compliance({"scenes": [{"title": "清爽控油"}]}) == []
    assert video_studio.scan_compliance("not-a-dict") == []


# ---------------------------------------------------------------- 渲染前预检
def test_preflight_douyin_pass_and_qianchuan_safe_area():
    storyboard = _vertical_storyboard()
    result = video_studio.preflight_storyboard(storyboard, platform="douyin")
    assert result["ok"] is True and result["publishable"] is True
    checks = {item["key"]: item for item in result["checks"]}
    assert checks["schema"]["ok"] and checks["aspect"]["ok"] and checks["duration"]["ok"]
    assert checks["resolution"]["ok"] and checks["fps"]["ok"] and checks["hook"]["ok"]
    assert checks["audio"]["ok"] is False and checks["audio"]["level"] == "warn"
    assert checks["compliance"]["ok"] and checks["safe_area"]["ok"]
    assert result["errors"] == []
    assert result["score"] == 94
    assert result["verdict"] == "基本可投，建议按提示优化"
    assert result["storyboard"]["name"] == "工坊竖版"

    qianchuan = video_studio.preflight_storyboard(storyboard, platform="qianchuan")
    assert qianchuan["publishable"] is True
    assert qianchuan["safe_area"]["overlaps"]
    assert {item["zone"] for item in qianchuan["safe_area"]["overlaps"]} == {"底部文案/组件区"}
    qian_checks = {item["key"]: item for item in qianchuan["checks"]}
    assert qian_checks["safe_area"]["ok"] is False
    assert any("安全区" in item or "底部文案" in item for item in qianchuan["warnings"])


def test_preflight_platform_errors_compliance_and_hook():
    tiny = _tiny_storyboard()
    tight = video_studio.preflight_storyboard(tiny, platform="douyin")
    checks = {item["key"]: item for item in tight["checks"]}
    assert tight["ok"] is True and tight["publishable"] is False
    assert checks["aspect"]["ok"] is True
    assert checks["duration"]["ok"] is False
    assert checks["resolution"]["ok"] is False
    assert checks["fps"]["ok"] is False
    assert tight["score"] == max(
        0, 100 - 20 * len(tight["errors"]) - 6 * len(tight["warnings"])
    )
    assert tight["verdict"] == "不建议直接投放：先修复阻断项"

    bad = _vertical_storyboard("极限词分镜")
    bad["scenes"][0]["title"] = "全网最低 销量第一"
    flagged = video_studio.preflight_storyboard(bad, platform="douyin")
    assert flagged["publishable"] is False
    assert flagged["compliance"]["total"] >= 2
    assert {"全网最低", "销量第一"} <= {hit["word"] for hit in flagged["compliance"]["hits"]}
    flagged_checks = {item["key"]: item for item in flagged["checks"]}
    assert flagged_checks["compliance"]["ok"] is False
    assert flagged_checks["compliance"]["level"] == "error"
    assert flagged["score"] < 100 and "不建议直接投放" in flagged["verdict"]

    no_hook = _vertical_storyboard("无钩子")
    no_hook["scenes"][0] = {"duration": 6.0, "color": "#101828"}
    hook_result = video_studio.preflight_storyboard(no_hook, platform="generic")
    hook_checks = {item["key"]: item for item in hook_result["checks"]}
    assert hook_checks["hook"]["ok"] is False
    assert "首镜" in hook_checks["hook"]["detail"]

    with pytest.raises(VideoRenderError, match="不支持的投放平台"):
        video_studio.preflight_storyboard(_vertical_storyboard(), platform="nope")

    invalid = video_studio.preflight_storyboard({"scenes": []}, platform="douyin")
    assert invalid["ok"] is False and invalid["score"] == 0
    assert invalid["verdict"] == "分镜校验未通过，无法预检"
    assert invalid["checks"][0]["key"] == "schema"


def test_preflight_tts_check_when_voiceover_configured():
    storyboard = _vertical_storyboard("带口播")
    storyboard["scenes"][0]["voiceover"] = "夏天出油到反光？三秒看懂油皮救星"
    result = video_studio.preflight_storyboard(storyboard, platform="douyin")
    checks = {item["key"]: item for item in result["checks"]}
    assert "tts" in checks
    assert checks["audio"]["ok"] is True
    assert checks["tts"]["ok"] is bool(video_render.tts_status()["available"])
    if checks["tts"]["ok"]:
        assert "配音引擎" in checks["tts"]["detail"]


# ---------------------------------------------------------------- 校验与 TTS
def test_validate_storyboard_voiceover_and_tts_fields():
    checked = video_render.validate_storyboard(
        {
            **TINY,
            "name": "口播分镜",
            "tts": {"voice": "Microsoft Huihui Desktop", "rate": 3},
            "scenes": [
                {"duration": 1.0, "color": "#101828", "voiceover": "欢迎了解这款清爽好物", "voice": "Microsoft Zira Desktop"},
                {"duration": 1.0, "color": "#0F766E", "voiceover": "长" * 300},
            ],
        }
    )
    assert checked["ok"] is True
    spec = checked["storyboard"]
    assert spec["has_audio"] is True and spec["has_voiceover"] is True
    assert spec["tts"] == {"voice": "Microsoft Huihui Desktop", "rate": 3}
    assert spec["scenes"][0]["voiceover"] == "欢迎了解这款清爽好物"
    assert spec["scenes"][0]["voice"] == "Microsoft Zira Desktop"
    assert len(spec["scenes"][1]["voiceover"]) == video_render.MAX_VOICEOVER_CHARS
    assert any("voiceover" in item and "截断" in item for item in checked["warnings"])

    normalized = video_render.validate_storyboard(
        {**TINY, "tts": {"rate": 99}, "scenes": [{"duration": 1, "color": "#101828", "voiceover": "口播"}]}
    )
    assert normalized["ok"] is True
    assert normalized["storyboard"]["tts"]["rate"] == 10
    assert any("tts.rate" in item for item in normalized["warnings"])

    bad_tts = video_render.validate_storyboard(
        {**TINY, "tts": "fast", "scenes": [{"duration": 1, "color": "#101828"}]}
    )
    assert bad_tts["ok"] is True
    assert any("tts" in item for item in bad_tts["warnings"])
    assert bad_tts["storyboard"]["has_voiceover"] is False

    too_long_voice = video_render.validate_storyboard(
        {
            **TINY,
            "scenes": [{"duration": 1, "color": "#101828", "voiceover": "口播", "voice": "v" * 80}],
        }
    )
    assert len(too_long_voice["storyboard"]["scenes"][0]["voice"]) == 60


def test_voiceover_tts_synthesis_and_render_extends_scene():
    status = video_render.tts_status(force=True)
    if not status["available"]:
        pytest.skip("当前环境没有可用 TTS，跳过真实配音渲染测试")
    storyboard = {
        "name": "口播成片",
        **TINY,
        "tts": {"rate": 1},
        "scenes": [
            {
                "duration": 0.6,
                "color": "#101828",
                "title": "口播测试",
                "voiceover": "欢迎了解这款清爽好物，今天下单更划算。",
            }
        ],
    }
    manifest = video_render.render_batch([storyboard], max_workers=1)
    item = manifest["items"][0]
    assert item["ok"] is True, item.get("error")
    assert item["render"]["voiceover_count"] == 1
    assert item["render"]["target_duration"] > 0.6
    probe = item["validation"]["probe"]
    assert probe["has_audio"] is True and probe["audio_codec"] == "aac"
    checks = {check["name"]: check for check in item["validation"]["checks"]}
    assert checks["音量"]["ok"] is True
    assert list((video_render.ASSET_DIR / "tts").glob("vo_*.wav"))

    # 再次合成命中缓存
    first = video_render.voiceover_audio_path("缓存测试文案", status.get("default_voice") or "", 0)
    second = video_render.voiceover_audio_path("缓存测试文案", status.get("default_voice") or "", 0)
    assert first == second and first.is_file()


def test_tts_voice_catalog_and_style_variants(monkeypatch, _studio_dirs):
    status = video_render.tts_status(force=True)
    if not status["available"]:
        pytest.skip("当前环境没有可用 TTS，跳过音色库测试")
    ids = [voice["id"] for voice in status["voices"]]
    assert status["default_voice"] in ids

    if status["provider"] == "windows_sapi":
        voices = status["voices"]
        assert len(voices) >= 4
        groups: dict[str, list[dict]] = {}
        for voice in voices:
            assert voice["id"] and voice["label"] and voice["desc"] and voice["base_voice"]
            assert voice["variant"] in {"standard", "bright", "lively", "gentle", "deep", "clear", "steady", "magnetic"}
            groups.setdefault(voice["base_voice"], []).append(voice)
        assert any(len(items) >= 3 for items in groups.values())
        default_voice = next(v for v in voices if v["id"] == status["default_voice"])
        variant = next(v for v in voices if v["base_voice"] == default_voice["base_voice"] and v["variant"] == "lively")
        assert variant["id"].endswith("@lively")
        selection = video_render._resolve_voice_selection(variant["id"])
        assert selection["base_voice"] == default_voice["base_voice"]
        assert selection["pitch"] > 0 and selection["tempo"] > 1

        tts_dir = _studio_dirs["assets"] / "tts"
        tts_dir.mkdir(parents=True, exist_ok=True)
        text = "夏天出油到反光？三秒看懂油皮救星。"
        base_path = video_render.synthesize_speech(text, default_voice["id"], 0, tts_dir / "base.wav")
        variant_path = video_render.synthesize_speech(text, variant["id"], 0, tts_dir / "variant.wav")
        assert base_path.stat().st_size > 100 and variant_path.stat().st_size > 100
        assert base_path.read_bytes() != variant_path.read_bytes()
        base_dur = video_render._probe_audio_duration(base_path)
        variant_dur = video_render._probe_audio_duration(variant_path)
        assert base_dur > 0.3 and variant_dur > 0.3
        assert 0.7 <= variant_dur / base_dur <= 1.15

        cache_base = video_render.voiceover_audio_path("变体缓存测试", default_voice["id"], 0)
        cache_variant = video_render.voiceover_audio_path("变体缓存测试", variant["id"], 0)
        assert cache_base != cache_variant and cache_base.is_file() and cache_variant.is_file()

        with pytest.raises(VideoRenderError, match="音色不可用"):
            video_render.synthesize_speech("测试", "Microsoft NotExist@lively", 0, tts_dir / "bad.wav")

    monkeypatch.setenv("VIDEO_TTS_API_BASE", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VIDEO_TTS_VOICE", "nova")
    monkeypatch.setattr(video_render, "_TTS_STATUS_CACHE", None)
    api_status = video_render.tts_status(force=True)
    assert api_status["provider"] == "openai_compatible"
    api_ids = [voice["id"] for voice in api_status["voices"]]
    assert api_status["default_voice"] == "nova" and api_ids[0] == "nova"
    assert {"alloy", "echo", "shimmer", "onyx"}.issubset(api_ids)
    assert len(api_status["voices"]) >= 10
    assert all(voice["label"] and voice["desc"] for voice in api_status["voices"])


# ---------------------------------------------------------------- 模板与占位符
def test_template_save_list_load_and_unsafe_names():
    template = _tiny_storyboard(
        "夏日模板",
        scenes=[
            {"duration": 0.5, "color": "#101828", "title": "{{标题}}", "subtitle": "{{卖点}}"},
            {"duration": 0.5, "color": "#0F766E", "title": "{{品牌}}", "subtitle": "到手价 {{价格}}"},
        ],
    )
    saved = video_studio.save_storyboard_file(template, "夏日模板")
    assert saved["ok"] is True and saved["name"] == "夏日模板"
    assert saved["path"] == "config/video_render/storyboards/夏日模板.json"
    assert saved["placeholders"] == sorted(["标题", "卖点", "品牌", "价格"])

    duplicate = video_studio.save_storyboard_file(template, "夏日模板")
    assert duplicate["name"] == "夏日模板_2"

    reserved = video_studio.save_storyboard_file(template, "CON")
    assert reserved["name"] == "_CON"

    safe = video_studio.save_storyboard_file(template, "../a/b:c")
    assert "/" not in safe["name"] and ":" not in safe["name"]

    folder = video_render.STORYBOARD_DIR
    (folder / "broken.json").write_text("{broken", encoding="utf-8")
    items = video_studio.list_templates()
    names = {item["name"] for item in items}
    assert {"夏日模板", "夏日模板_2", "_CON"} <= names
    summary = next(item for item in items if item["name"] == "夏日模板")
    assert summary["scene_count"] == 2 and summary["duration"] == 1.0
    assert summary["width"] == 180 and summary["height"] == 320 and summary["fps"] == 15
    assert summary["placeholders"] == sorted(["标题", "卖点", "品牌", "价格"])
    assert summary["has_bgm"] is False and summary["has_voiceover"] is False

    loaded = video_studio.load_template("夏日模板")
    assert loaded["name"] == "夏日模板"
    assert loaded["scenes"][0]["title"] == "{{标题}}"
    loaded["scenes"][0]["title"] = "被改动"
    assert video_studio.load_template("夏日模板")["scenes"][0]["title"] == "{{标题}}"

    for bad_name in ("", "  ", "../escape", "a/b", "..\\x"):
        with pytest.raises(VideoRenderError, match="模板名称不合法"):
            video_studio.load_template(bad_name)
    with pytest.raises(VideoRenderError, match="分镜模板不存在"):
        video_studio.load_template("不存在的模板")

    with pytest.raises(VideoRenderError, match="分镜校验失败"):
        video_studio.save_storyboard_file({"scenes": []}, "坏分镜")
    with pytest.raises(VideoRenderError, match="分镜必须是 JSON 对象"):
        video_studio.save_storyboard_file("not-a-dict", "坏分镜")  # type: ignore[arg-type]


def test_placeholders_and_apply_variables():
    storyboard = _tiny_storyboard(
        "变量测试",
        scenes=[{"duration": 0.5, "color": "#101828", "title": "{{ 标题 }}", "voiceover": "{{口播}}"}],
    )
    assert video_studio.find_placeholders(storyboard) == sorted(["标题", "口播"])
    filled = video_studio.apply_variables(storyboard, {"标题": "清爽控油", "口播": "欢迎了解"})
    assert filled["scenes"][0]["title"] == "清爽控油"
    assert filled["scenes"][0]["voiceover"] == "欢迎了解"
    assert storyboard["scenes"][0]["title"] == "{{ 标题 }}"
    with pytest.raises(VideoRenderError, match="变量表缺少字段：口播、标题"):
        video_studio.apply_variables(storyboard, {"其他": "x"})


# ---------------------------------------------------------------- 批量矩阵与多尺寸
def test_render_matrix_rows_validation_and_limits():
    template = _tiny_storyboard(
        "矩阵模板",
        scenes=[
            {"duration": 0.5, "color": "#101828", "title": "{{标题}}", "subtitle": "{{卖点}}"},
            {"duration": 0.5, "color": "#0F766E", "title": "现在下单", "subtitle": "到手价 {{价格}}"},
        ],
    )
    with pytest.raises(VideoRenderError, match="至少提供 1 行"):
        video_studio.render_matrix(template, [])
    with pytest.raises(VideoRenderError, match="变量表缺少字段"):
        video_studio.render_matrix(template, [{"标题": "只有标题"}])
    with pytest.raises(VideoRenderError, match="单次最多渲染 20 条"):
        video_studio.render_matrix(
            template,
            [{"标题": f"标题{i}", "卖点": "卖点", "价格": "59"} for i in range(21)],
        )

    manifest = video_studio.render_matrix(
        template,
        [
            {"标题": "清爽控油", "卖点": "12 小时", "价格": "59"},
            {"标题": "温和保湿", "卖点": "不拔干", "价格": "69"},
        ],
        max_workers=1,
    )
    assert manifest["summary"]["total"] == 2 and manifest["summary"]["ok"] == 2
    names = [item["name"] for item in manifest["items"]]
    assert names == ["矩阵模板_01", "矩阵模板_02"]
    assert all(item["ok"] and item["validation"]["ok"] for item in manifest["items"])
    assert manifest["items"][0]["render"]["width"] == 180

    single_row = video_studio.render_matrix(
        template,
        [{"标题": "单行", "卖点": "卖点", "价格": "59"}],
        max_workers=1,
    )
    assert single_row["items"][0]["name"] == "矩阵模板"


def test_aspects_adapt_and_render_variants():
    assert video_render.validate_aspects(None) == []
    assert video_render.validate_aspects("1:1") == ["1:1"]
    assert video_render.validate_aspects(["9:16", "9:16", "1:1"]) == ["9:16", "1:1"]
    with pytest.raises(VideoRenderError, match="不支持画幅"):
        video_render.validate_aspects(["3:2"])
    with pytest.raises(VideoRenderError, match="画幅数组"):
        video_render.validate_aspects({"aspect": "1:1"})

    storyboard = _tiny_storyboard("多尺寸", scenes=[{"duration": 0.5, "color": "#101828", "title": "标题"}])
    adapted = video_render.adapt_storyboard_aspect(storyboard, "1:1")
    assert adapted["name"] == "多尺寸_1x1"
    assert (adapted["width"], adapted["height"]) == (1080, 1080)
    assert (storyboard["width"], storyboard["height"]) == (180, 320)
    again = video_render.adapt_storyboard_aspect(adapted, "16:9")
    assert again["name"] == "多尺寸_16x9" and (again["width"], again["height"]) == (1920, 1080)

    entries = video_render.expand_aspect_entries(storyboard, ["9:16", "4:5", "1:1", "16:9"])
    assert [entry["aspect"] for entry in entries] == ["9:16", "4:5", "1:1", "16:9"]
    assert [entry["storyboard"]["name"] for entry in entries] == [
        "多尺寸_9x16",
        "多尺寸_4x5",
        "多尺寸_1x1",
        "多尺寸_16x9",
    ]
    assert [entry["storyboard"]["width"] for entry in entries] == [1080, 1080, 1080, 1920]
    assert [entry["storyboard"]["height"] for entry in entries] == [1920, 1350, 1080, 1080]

    manifest = video_render.render_variants(storyboard, ["1:1"])
    assert manifest["summary"]["total"] == 1 and manifest["summary"]["ok"] == 1
    item = manifest["items"][0]
    assert item["ok"] is True and item["aspect"] == "1:1"
    assert item["name"] == "多尺寸_1x1"
    assert (item["validation"]["probe"]["width"], item["validation"]["probe"]["height"]) == (1080, 1080)


# ---------------------------------------------------------------- HTTP 接口
def test_video_studio_api_flow():
    template = _tiny_storyboard(
        "接口模板",
        scenes=[
            {"duration": 0.5, "color": "#101828", "title": "{{标题}}", "subtitle": "{{卖点}}"},
            {"duration": 0.5, "color": "#0F766E", "title": "点击了解", "subtitle": "{{卖点}}"},
        ],
    )
    with TestClient(app) as client:
        status = client.get("/video-render/status")
        assert status.status_code == 200
        body = status.json()
        assert body["tts"]["provider"] in {"windows_sapi", "openai_compatible", ""}
        assert body["compliance_word_count"] == len(video_studio.COMPLIANCE_TERMS)
        assert {"douyin", "generic"} <= {item["id"] for item in body["platforms"]}
        assert {item["value"] for item in body["aspects"]} == {"9:16", "4:5", "1:1", "16:9"}

        platforms = client.get("/video-render/platforms")
        assert platforms.status_code == 200
        assert "platforms" in platforms.json() and "aspects" in platforms.json()

        preflight = client.post(
            "/video-render/preflight",
            json={"storyboard": _vertical_storyboard(), "platform": "douyin"},
        )
        assert preflight.status_code == 200
        pf = preflight.json()
        assert pf["platform"]["id"] == "douyin" and pf["publishable"] is True
        assert {item["key"] for item in pf["checks"]} >= {
            "schema", "aspect", "duration", "audio", "compliance", "safe_area", "hook",
        }

        flagged = client.post(
            "/video-render/preflight",
            json={
                "storyboard": _vertical_storyboard("极限词", scenes=[{"duration": 6, "color": "#101828", "title": "全网最低"}]),
                "platform": "generic",
            },
        )
        assert flagged.status_code == 200
        assert flagged.json()["publishable"] is False
        assert any(hit["word"] == "全网最低" for hit in flagged.json()["compliance"]["hits"])

        assert client.post("/video-render/preflight", json={}).status_code == 400
        assert (
            client.post(
                "/video-render/preflight",
                json={"storyboard": _tiny_storyboard(), "platform": "unknown"},
            ).status_code
            == 400
        )

        saved = client.post(
            "/video-render/storyboards/save",
            json={"storyboard": template, "name": "接口模板"},
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["name"] == "接口模板"
        assert saved_body["placeholders"] == ["卖点", "标题"]

        bad_save = client.post(
            "/video-render/storyboards/save",
            json={"storyboard": {"scenes": []}, "name": "坏模板"},
        )
        assert bad_save.status_code == 400

        templates = client.get("/video-render/templates")
        assert templates.status_code == 200
        assert "接口模板" in {item["name"] for item in templates.json()["items"]}

        detail = client.get("/video-render/templates/接口模板")
        assert detail.status_code == 200
        detail_body = detail.json()
        assert detail_body["name"] == "接口模板"
        assert detail_body["asset_dir"] == "storyboards"
        assert detail_body["placeholders"] == ["卖点", "标题"]
        assert detail_body["storyboard"]["scenes"][0]["title"] == "{{标题}}"
        assert client.get("/video-render/templates/不存在").status_code == 404

        tpl_preflight = client.post(
            "/video-render/preflight",
            json={"template": "接口模板", "platform": "generic"},
        )
        assert tpl_preflight.status_code == 200
        assert tpl_preflight.json()["ok"] is True

        matrix = client.post(
            "/video-render/render-matrix",
            json={
                "template": "接口模板",
                "variables": [{"标题": "清爽控油", "卖点": "12 小时"}],
            },
        )
        assert matrix.status_code == 200
        matrix_body = matrix.json()
        assert matrix_body["ok"] is True and matrix_body["summary"]["ok"] == 1
        assert matrix_body["items"][0]["name"] == "接口模板"
        assert matrix_body["items"][0]["download_url"].startswith(
            f"/video-render/jobs/{matrix_body['job_id']}/videos/"
        )

        too_many = client.post(
            "/video-render/render-matrix",
            json={
                "template": "接口模板",
                "variables": [{"标题": f"标题{i}", "卖点": "卖点"} for i in range(21)],
            },
        )
        assert too_many.status_code == 400 and "20" in too_many.json()["detail"]
        assert client.post("/video-render/render-matrix", json={"template": "接口模板"}).status_code == 400
        assert client.post("/video-render/render-matrix", json={}).status_code == 400

        variants = client.post(
            "/video-render/render",
            json={
                "storyboard": _tiny_storyboard("画幅套件", scenes=[{"duration": 0.5, "color": "#101828", "title": "标题"}]),
                "aspects": ["1:1"],
            },
        )
        assert variants.status_code == 200
        variant_body = variants.json()
        assert variant_body["summary"]["total"] == 1 and variant_body["summary"]["ok"] == 1
        item = variant_body["items"][0]
        assert item["aspect"] == "1:1" and item["name"] == "画幅套件_1x1"
        assert (item["validation"]["probe"]["width"], item["validation"]["probe"]["height"]) == (1080, 1080)

        bad_aspect = client.post(
            "/video-render/render",
            json={"storyboard": _tiny_storyboard(), "aspects": ["3:2"]},
        )
        assert bad_aspect.status_code == 400


def test_template_with_placeholders_renders_and_saved_json_is_valid():
    template = _tiny_storyboard(
        "落盘模板",
        scenes=[{"duration": 0.5, "color": "#101828", "title": "{{标题}}", "voiceover": "{{口播}}"}],
    )
    saved = video_studio.save_storyboard_file(template, "落盘模板")
    path = video_render.STORYBOARD_DIR / f"{saved['name']}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["name"] == "落盘模板"
    assert raw["scenes"][0]["title"] == "{{标题}}"
    assert video_studio.find_placeholders(raw) == ["口播", "标题"]
