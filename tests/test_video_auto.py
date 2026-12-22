"""视频工坊 AI 自动化测试：需求规划、AI 优化/修复、确定性合规替换、一键成片流水线与 HTTP 接口。"""

import io
import json
import wave

import pytest
from fastapi.testclient import TestClient

from app.core import video_auto, video_brand, video_render, video_script, video_studio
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
    for name in ("VIDEO_TTS_API_BASE", "VIDEO_TTS_API_KEY", "VIDEO_TTS_MODEL", "VIDEO_TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)
    return {"root": root, "assets": assets}


def _wav_bytes(seconds: float = 0.5) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buffer.getvalue()


def _enable_llm(monkeypatch, enabled=True):
    state = {"available": enabled}
    monkeypatch.setattr(
        type(video_script.llm_client),
        "available",
        property(lambda self: state["available"]),
    )
    return state


def _record_billing(monkeypatch):
    notes = []
    monkeypatch.setattr(video_script, "_bill", lambda owner: notes.append(("generate", owner)))
    monkeypatch.setattr(
        video_script, "_bill_note", lambda owner, note: notes.append((note, owner))
    )
    return notes


def _fake_tts_catalog():
    return {
        "available": True,
        "provider": "windows_sapi",
        "provider_label": "测试音色",
        "voices": [
            {
                "id": "MMicrosoft Huihui Desktop",
                "name": "Microsoft Huihui Desktop",
                "label": "慧慧 · 标准女声",
                "gender": "Female",
                "style": "标准",
                "desc": "系统原声，通用口播",
                "variant": "standard",
            },
            {
                "id": "MMicrosoft Huihui Desktop@lively",
                "name": "Microsoft Huihui Desktop",
                "label": "慧慧 · 活泼女声",
                "gender": "Female",
                "style": "活泼",
                "desc": "更快更跳，适合促销 / 种草",
                "variant": "lively",
            },
            {
                "id": "MMicrosoft Kangkang@clear",
                "name": "Microsoft Kangkang",
                "label": "康康 · 清朗男声",
                "gender": "Male",
                "style": "清朗",
                "desc": "音调更亮，适合科技 / 测评",
                "variant": "clear",
            },
        ],
        "default_voice": "MMicrosoft Huihui Desktop",
        "model": "",
        "error": "",
    }


def _raw_storyboard(**overrides):
    data = {
        "name": "散粉测试脚本",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "duration": 3,
                "color": "#101828",
                "title": "夏天出油到反光？",
                "subtitle": "通勤两小时就花妆",
                "voiceover": "一到下午 T 区反光，补妆越补越厚？",
            },
            {
                "duration": 4,
                "color": "#0F766E",
                "title": "上脸即刻哑光",
                "subtitle": "粉质细腻不结块",
                "voiceover": "轻拍一层就是柔焦雾面感。",
            },
            {
                "duration": 5,
                "color": "#1D4ED8",
                "title": "现在下单第二件半价",
                "subtitle": "点击左下角查看详情",
                "voiceover": "现在下单第二件半价，点击左下角看详情。",
            },
        ],
    }
    data.update(overrides)
    return data


def _fake_generated_storyboard():
    return {
        "name": "散粉控油 AI 脚本",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "scenes": [
            {
                "duration": 3,
                "color": "#101828",
                "title": "夏天出油到反光？",
                "subtitle": "通勤两小时就花妆",
                "voiceover": "一到下午 T 区反光，补妆越补越厚？",
            },
            {
                "duration": 4,
                "color": "#0F766E",
                "title": "上脸即刻哑光",
                "subtitle": "粉质细腻不结块",
                "voiceover": "轻拍一层就是柔焦雾面感。",
            },
            {
                "duration": 5,
                "color": "#1D4ED8",
                "title": "现在下单第二件半价",
                "subtitle": "点击左下角查看详情",
                "voiceover": "现在下单第二件半价，点击左下角看详情。",
            },
        ],
    }


def test_plan_brief_normalizes_model_output_and_bills(monkeypatch):
    captured = {}

    def fake_chat(system, prompt, **kwargs):
        captured["prompt"] = prompt
        captured["kwargs"] = kwargs
        return json.dumps(
            {
                "product": "清透控油散粉",
                "brand_name": "清透研究所",
                "selling_points": ["哑光控油", "不假白", " ", "细腻不卡粉"],
                "audience": "夏天通勤女生",
                "platform": "unknown-platform",
                "aspect": "2:1",
                "scene_count": 20,
                "duration": 999,
                "tone": "随便写",
                "offer": "第二件半价",
                "cta": "",
                "extra": "开头用反问",
                "suggested_voice": "MMicrosoft Huihui Desktop@lively",
                "suggested_bgm_keyword": "轻快",
            },
            ensure_ascii=False,
        )

    _enable_llm(monkeypatch)
    notes = _record_billing(monkeypatch)
    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts_catalog())

    result = video_script.plan_brief("控油散粉，通勤女生夏天不脱妆", platform="douyin", owner="u_plan")
    assert result["planned"] is True
    assert result["product"] == "清透控油散粉"
    assert result["selling_points"] == "哑光控油；不假白；细腻不卡粉"
    assert result["platform"] == "douyin"  # 非法平台回退到请求默认平台
    assert result["aspect"] == "9:16"
    assert result["scene_count"] == 8  # 收敛到上限
    assert result["duration"] == 60  # 收敛到平台 / 总时长上限
    assert result["tone"] == "高能种草"
    assert result["cta"] == "点击左下角查看详情"
    assert result["suggested_voice"] == "MMicrosoft Huihui Desktop@lively"
    assert result["suggested_bgm_keyword"] == "轻快"
    assert notes == [("AI 规划视频简报", "u_plan")]
    assert "MMicrosoft Huihui Desktop@lively" in captured["prompt"]
    assert captured["kwargs"]["json_mode"] is True


def test_plan_brief_fallbacks_and_errors(monkeypatch):
    _enable_llm(monkeypatch)
    notes = _record_billing(monkeypatch)
    monkeypatch.setattr(
        video_script.llm_client,
        "chat",
        lambda *a, **k: json.dumps({"product": "", "selling_points": []}, ensure_ascii=False),
    )
    # 商品和卖点为空时用原始描述兜底，保证一句话也能继续生成
    result = video_script.plan_brief("清透控油散粉夏天用", platform="douyin")
    assert result["product"] == "清透控油散粉夏天用"
    assert result["selling_points"] == "清透控油散粉夏天用"
    assert result["duration"] >= 5 and result["scene_count"] >= 3
    assert notes and notes[-1][0] == "AI 规划视频简报"

    with pytest.raises(VideoScriptError, match="一句话描述"):
        video_script.plan_brief(" ")
    with pytest.raises(VideoScriptError, match="不支持的投放平台"):
        video_script.plan_brief("测试", platform="nope")

    monkeypatch.setattr(video_script.llm_client, "chat", lambda *a, **k: "not json")
    with pytest.raises(VideoScriptError, match="不是合法 JSON"):
        video_script.plan_brief("控油散粉")


def test_optimize_storyboard_merges_copy_and_preserves_structure(monkeypatch):
    _enable_llm(monkeypatch)
    notes = _record_billing(monkeypatch)
    # 准备素材文件：验证带背景素材的镜头背景不被改写、颜色不覆盖
    (video_render.ASSET_DIR / "bg.png").write_bytes(b"fake-image")
    video_studio.save_asset_stream("bgm.mp3", io.BytesIO(b"fake-bgm"))
    raw = _raw_storyboard()
    raw["scenes"][0].pop("color")
    raw["scenes"][0]["image"] = "bg.png"
    raw["tts"] = {"voice": "v_test", "rate": 1}
    raw["bgm"] = {"path": "bgm.mp3", "volume": 0.2}
    raw["brand"] = {"watermark_text": "清透研究所", "brand_color": "#2563EB"}

    def fake_chat(system, prompt, **kwargs):
        assert "固定约束：镜头数量必须保持 3 镜" in prompt
        assert "目标时长" in prompt or "12.0 秒" in prompt
        return json.dumps(
            {
                "summary": "强化前 3 秒反问钩子并精简字幕",
                "scenes": [
                    {
                        "title": "下午 T 区反光？",
                        "subtitle": "通勤两小时花妆？",
                        "voiceover": "下午 T 区反光，补妆越补越厚？",
                        "duration": 2.5,
                        "color": "#B42318",
                    },
                    {"title": "一拍柔焦哑光", "subtitle": "粉质细腻不结块", "voiceover": "", "duration": 4},
                    {"title": "第二件半价", "subtitle": "点击左下角看详情", "voiceover": "现在下单第二件半价。", "duration": 5.5},
                ],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)
    result = video_script.optimize_storyboard({"storyboard": raw, "mode": "optimize"}, owner="u_opt")
    assert result["ok"] is True and result["mode"] == "optimize"
    assert notes == [("AI 优化视频分镜", "u_opt")]
    assert result["summary"] == "强化前 3 秒反问钩子并精简字幕"
    storyboard = result["storyboard"]
    assert len(storyboard["scenes"]) == 3
    assert sum(scene["duration"] for scene in storyboard["scenes"]) == pytest.approx(12.0)
    assert storyboard["scenes"][0]["title"] == "下午 T 区反光？"
    # 带图片素材的镜头保留原背景，不被 AI 返回的 color 覆盖
    assert storyboard["scenes"][0]["image"] == "bg.png"
    assert "color" not in storyboard["scenes"][0]
    # 纯色镜头允许模型调整颜色；空 voiceover 不覆盖原口播
    assert storyboard["scenes"][1]["color"] == "#0F766E"
    assert storyboard["scenes"][1]["voiceover"] == "轻拍一层就是柔焦雾面感。"
    # 原配音 / BGM / 品牌配置完整保留
    assert storyboard["tts"] == {"voice": "v_test", "rate": 1}
    assert storyboard["bgm"]["volume"] == 0.2
    assert storyboard["brand"]["watermark_text"] == "清透研究所"
    assert any("第 1 镜标题" in item for item in result["changes"])
    assert video_render.validate_storyboard(storyboard)["ok"] is True


def test_fix_mode_sanitizes_all_high_risk_terms(monkeypatch):
    # 所有合规词都必须有确定性替换，且替换结果不再命中任何禁用词
    terms = [term for term, _ in video_studio.COMPLIANCE_TERMS]
    assert set(terms) <= set(video_script.COMPLIANCE_REPLACEMENTS)
    for term in terms:
        fixed, fixes = video_script.sanitize_storyboard_compliance(
            {"scenes": [{"title": f"这是{term}方案", "subtitle": "", "voiceover": ""}]}
        )
        block = fixed["scenes"][0]["title"]
        assert fixes and term not in block
        hits = video_studio.scan_compliance(fixed)
        assert hits == [], f"{term} 替换后仍命中：{hits}"

    _enable_llm(monkeypatch)
    notes = _record_billing(monkeypatch)
    raw = _raw_storyboard()
    raw["scenes"][0]["title"] = "全网最低价，100% 有效"
    raw["scenes"][0]["voiceover"] = "这是最后一天，绝对有效"
    raw["brand"] = {
        "watermark_text": "全网第一",
        "disclaimer": "无效退款",
        "outro": {"title": "限时秒杀", "subtitle": "仅此一次", "voiceover": "稳赚不赔"},
    }

    def fake_chat(system, prompt, **kwargs):
        assert "合规修复" in prompt
        return json.dumps(
            {
                "summary": "替换绝对化表述",
                "scenes": [
                    {"title": "很多用户反馈的控油方案", "subtitle": "通勤两小时也清爽", "voiceover": "下午 T 区反光？", "duration": 3},
                    # 模型不听话仍输出高风险词，确定性替换兜底
                    {"title": "全网最低价", "subtitle": "排名第一", "voiceover": "最后一天活动", "duration": 4},
                    {"title": "第二件半价", "subtitle": "点击左下角看详情", "voiceover": "现在下单第二件半价。", "duration": 5},
                ],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)
    result = video_script.optimize_storyboard({"storyboard": raw, "mode": "fix"}, owner="u_fix")
    assert result["ok"] is True and result["mode"] == "fix"
    assert notes == [("AI 合规修复视频分镜", "u_fix")]
    assert result["compliance_before"] >= 1
    assert result["compliance_after"] == 0
    assert video_studio.scan_compliance(result["storyboard"]) == []
    assert result["storyboard"]["brand"]["watermark_text"] != "全网第一"
    assert result["storyboard"]["brand"]["disclaimer"] != "无效退款"
    assert result["storyboard"]["brand"]["outro"]["title"] != "限时秒杀"
    assert any("合规自动替换" in item for item in result["changes"])
    assert video_render.validate_storyboard(result["storyboard"])["ok"] is True


def test_pick_bgm_skips_voiceover_and_prefers_keyword(_dirs):
    video_studio.save_asset_stream("口播配音.wav", io.BytesIO(_wav_bytes()))
    video_studio.save_asset_stream("普通背景音乐.wav", io.BytesIO(_wav_bytes()))
    video_studio.save_asset_stream("轻快促销bgm.wav", io.BytesIO(_wav_bytes()))
    video_studio.save_asset_stream("损坏配乐.wav", io.BytesIO(b"not-a-real-audio"))
    picked = video_auto._pick_bgm("轻快")
    assert picked is not None and picked["name"] == "轻快促销bgm.wav"
    # 没有合法音频时宁可跳过，也不把损坏文件交给混音
    for item in video_studio.list_assets("audio")["items"]:
        if item["name"] != "损坏配乐.wav":
            video_studio.delete_asset(item["name"])
    assert video_auto._pick_bgm("轻快") is None


def test_auto_produce_full_pipeline_with_brand_voice_bgm_and_render(monkeypatch, _dirs):
    _enable_llm(monkeypatch)
    notes = _record_billing(monkeypatch)
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts_catalog())
    video_studio.save_asset_stream("轻快促销bgm.wav", io.BytesIO(_wav_bytes()))
    preset = video_brand.save_brand(
        {
            "name": "清透研究所品牌包",
            "logo": "",
            "logo_position": "top-left",
            "brand_color": "#0F766E",
            "watermark_text": "清透研究所",
            "disclaimer": "效果因人而异",
            "outro": {
                "title": "清透研究所",
                "subtitle": "点击关注不迷路",
                "voiceover": "关注清透研究所，了解更多。",
                "duration": 2.5,
            },
        }
    )

    responses = [
        # 1) plan_brief
        json.dumps(
            {
                "product": "清透控油散粉",
                "brand_name": "清透研究所",
                "selling_points": ["哑光控油", "不假白", "细腻不卡粉"],
                "audience": "夏天通勤女生",
                "platform": "douyin",
                "aspect": "9:16",
                "duration": 12,
                "scene_count": 3,
                "tone": "高能种草",
                "offer": "第二件半价",
                "cta": "点击左下角查看详情",
                "extra": "开头用反问",
                "suggested_voice": "MMicrosoft Huihui Desktop@lively",
                "suggested_bgm_keyword": "轻快",
            },
            ensure_ascii=False,
        ),
        # 2) generate_storyboard
        json.dumps(
            {
                "name": "散粉控油 AI 脚本",
                "scenes": [
                    {"duration": 3, "color": "#101828", "title": "夏天出油到反光？", "subtitle": "通勤两小时花妆", "voiceover": "下午 T 区反光？"},
                    {"duration": 4, "color": "#0F766E", "title": "上脸即刻哑光", "subtitle": "粉质细腻不结块", "voiceover": "轻拍一层就是柔焦感。"},
                    {"duration": 5, "color": "#1D4ED8", "title": "全网最低价", "subtitle": "点击左下角查看详情", "voiceover": "现在下单第二件半价。"},
                ],
            },
            ensure_ascii=False,
        ),
        # 3) optimize polish
        json.dumps(
            {
                "summary": "强化钩子并精简字幕",
                "scenes": [
                    {"title": "下午 T 区反光？", "subtitle": "通勤两小时花妆？", "voiceover": "下午 T 区反光？", "duration": 3},
                    {"title": "一拍柔焦哑光", "subtitle": "粉质细腻不结块", "voiceover": "轻拍一层就是柔焦感。", "duration": 4},
                    {"title": "第二件半价", "subtitle": "点击左下角看详情", "voiceover": "现在下单第二件半价。", "duration": 5},
                ],
            },
            ensure_ascii=False,
        ),
    ]
    calls = []

    def fake_chat(system, prompt, **kwargs):
        calls.append(prompt)
        return responses.pop(0)

    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)

    captured = {}

    def fake_render(storyboard, **kwargs):
        captured["storyboard"] = storyboard
        return {
            "job_id": "vr_test_auto_001",
            "created_at": "2026-12-22T15:00:00",
            "schema_version": 1,
            "output_dir": "vr_test_auto_001",
            "summary": {"total": 1, "ok": 1, "failed": 0, "elapsed_sec": 1.5},
            "items": [
                {
                    "name": "散粉控油 AI 脚本",
                    "file": "散粉控油_AI_脚本.mp4",
                    "ok": True,
                    "rendered": True,
                    "render": {"scenes": 4, "target_duration": 14.5},
                }
            ],
        }

    monkeypatch.setattr(video_render, "render_single", fake_render)

    result = video_auto.auto_produce(
        {
            "prompt": "清透控油散粉，夏天通勤女生，哑光控油不假白，第二件半价",
            "brand_id": preset["id"],
            "auto_render": True,
            "polish": True,
        },
        owner="u_auto",
    )
    assert result["ok"] is True, result
    assert len(calls) == 3
    steps = {step["key"]: step for step in result["steps"]}
    assert steps["plan"]["status"] == "done"
    assert steps["storyboard"]["status"] == "done"
    assert steps["polish"]["status"] == "done" and "强化钩子" in steps["polish"]["detail"]
    assert steps["brand"]["status"] == "done" and "清透研究所品牌包" in steps["brand"]["detail"]
    assert steps["voice"]["status"] == "done" and "慧慧 · 活泼女声" in steps["voice"]["detail"]
    assert steps["bgm"]["status"] == "done" and "轻快促销bgm.wav" in steps["bgm"]["detail"]
    assert steps["render"]["status"] == "done" and "vr_test_auto_001" in steps["render"]["detail"]
    assert steps["autofix"]["status"] == "skipped"

    storyboard = result["storyboard"]
    assert storyboard["brand"]["preset_id"] == preset["id"]
    assert storyboard["brand"]["watermark_text"] == "清透研究所"
    assert storyboard["brand"]["outro"]["title"] == "清透研究所"
    assert storyboard["tts"] == {"voice": "MMicrosoft Huihui Desktop@lively", "rate": 0}
    assert storyboard["bgm"] == {"path": "轻快促销bgm.wav", "volume": 0.16}
    assert result["automation"]["brand"]["name"] == "清透研究所品牌包"
    assert result["automation"]["voice"]["id"] == "MMicrosoft Huihui Desktop@lively"
    assert result["automation"]["bgm"]["name"] == "轻快促销bgm.wav"
    assert result["automation"]["polished"] is True
    assert result["preflight"]["publishable"] is True
    assert result["preflight"]["compliance"]["total"] == 0
    assert result["job"]["ok"] is True and result["job"]["job_id"] == "vr_test_auto_001"
    assert result["job"]["items"][0]["download_url"].endswith("%E7%B4%A0%E6%9D%90.mp4") is False
    assert captured["storyboard"]["tts"]["voice"] == "MMicrosoft Huihui Desktop@lively"
    # 3 次模型调用（规划 / 生成 / 润色）均计费
    assert ("AI 规划视频简报", "u_auto") in notes
    assert ("generate", "u_auto") in notes
    assert ("AI 优化视频分镜", "u_auto") in notes


def test_auto_produce_degrades_when_polish_fails_and_auto_render_false(monkeypatch):
    _enable_llm(monkeypatch)
    _record_billing(monkeypatch)
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts_catalog())

    def fake_chat(system, prompt, **kwargs):
        if "策划" in system:
            return json.dumps(
                {
                    "product": "清透控油散粉",
                    "selling_points": ["哑光控油", "不假白"],
                    "audience": "通勤女生",
                    "platform": "douyin",
                    "aspect": "9:16",
                    "duration": 12,
                    "scene_count": 3,
                    "tone": "专业测评",
                    "cta": "点击看详情",
                },
                ensure_ascii=False,
            )
        if "广告法合规编辑" not in system:
            return json.dumps(_fake_generated_storyboard(), ensure_ascii=False)
        raise RuntimeError("polish upstream timeout")

    monkeypatch.setattr(video_script.llm_client, "chat", fake_chat)
    result = video_auto.auto_produce(
        {"prompt": "控油散粉测评", "polish": True, "auto_render": False, "use_brand": False},
        owner="u_deg",
    )
    assert result["ok"] is True
    steps = {step["key"]: step for step in result["steps"]}
    assert steps["polish"]["status"] == "failed" and "已跳过润色" in steps["polish"]["detail"]
    assert steps["brand"]["status"] == "skipped"
    assert steps["voice"]["status"] == "done"
    # 专业测评应优先匹配清朗 / 标准类音色
    assert result["automation"]["voice"]["id"] in {
        "MMicrosoft Kangkang@clear",
        "MMicrosoft Huihui Desktop",
    }
    assert steps["bgm"]["status"] == "skipped"
    assert steps["render"]["status"] == "skipped"
    assert result["job"] is None
    assert result["preflight"]["publishable"] is True


def test_auto_produce_render_failure_returns_storyboard_and_error(monkeypatch):
    _enable_llm(monkeypatch)
    _record_billing(monkeypatch)
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts_catalog())
    monkeypatch.setattr(
        video_script,
        "generate_storyboard",
        lambda brief, owner="": {
            "ok": True,
            "storyboard": _fake_generated_storyboard(),
            "scene_count": 3,
            "total_duration": 12.0,
            "suggestions": [],
            "model": "fake-model",
            "usage": {},
        },
    )
    monkeypatch.setattr(video_render, "render_single", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ffmpeg 异常")))
    result = video_auto.auto_produce(
        {
            "product": "控油散粉",
            "selling_points": "哑光；不假白",
            "platform": "douyin",
            "aspect": "9:16",
            "duration": 12,
            "scene_count": 3,
            "polish": False,
            "use_brand": False,
            "auto_render": True,
        }
    )
    assert result["ok"] is False
    assert result["error"] == "ffmpeg 异常"
    steps = {step["key"]: step for step in result["steps"]}
    assert steps["render"]["status"] == "failed"
    assert len(result["storyboard"]["scenes"]) == 3


def test_auto_produce_validation_errors(monkeypatch):
    _enable_llm(monkeypatch)
    with pytest.raises(VideoScriptError, match="请先描述"):
        video_auto.auto_produce({"prompt": ""})
    with pytest.raises(VideoScriptError, match="不支持的投放平台"):
        video_auto.auto_produce({"prompt": "散粉", "platform": "nope"})
    with pytest.raises(VideoScriptError, match="不支持画幅"):
        video_auto.auto_produce(
            {"product": "散粉", "selling_points": "控油", "aspect": "2:1", "auto_render": False}
        )
    state = _enable_llm(monkeypatch, enabled=False)
    with pytest.raises(VideoScriptError, match="尚未配置可用模型"):
        video_auto.auto_produce({"prompt": "清透控油散粉", "auto_render": False})
    state["available"] = True


def test_auto_produce_retries_render_without_bad_bgm(monkeypatch):
    _enable_llm(monkeypatch)
    _record_billing(monkeypatch)
    monkeypatch.setattr(video_render, "tts_status", lambda force=False: _fake_tts_catalog())
    video_studio.save_asset_stream("轻快bgm.wav", io.BytesIO(_wav_bytes()))
    # 模拟探测阶段认为可用，但真实混音失败，流水线应自动去除 BGM 重试
    monkeypatch.setattr(video_render, "_probe_audio_duration", lambda path: 2.0)
    monkeypatch.setattr(
        video_script,
        "generate_storyboard",
        lambda brief, owner="": {
            "ok": True,
            "storyboard": _fake_generated_storyboard(),
            "scene_count": 3,
            "total_duration": 12.0,
            "suggestions": [],
            "model": "fake-model",
            "usage": {},
        },
    )
    calls = []

    def fake_render(storyboard, **kwargs):
        calls.append("bgm" if storyboard.get("bgm") else "plain")
        if storyboard.get("bgm"):
            raise RuntimeError("BGM 混音失败：Invalid data found when processing input")
        return {
            "job_id": "vr_retry_plain_001",
            "created_at": "2026-12-22T15:10:00",
            "schema_version": 1,
            "output_dir": "vr_retry_plain_001",
            "summary": {"total": 1, "ok": 1, "failed": 0, "elapsed_sec": 1.0},
            "items": [
                {
                    "name": "散粉控油 AI 脚本",
                    "file": "video.mp4",
                    "ok": True,
                    "rendered": True,
                    "render": {"scenes": 3, "target_duration": 12.0},
                }
            ],
        }

    monkeypatch.setattr(video_render, "render_single", fake_render)
    result = video_auto.auto_produce(
        {
            "product": "控油散粉",
            "selling_points": "哑光；不假白",
            "platform": "douyin",
            "aspect": "9:16",
            "duration": 12,
            "scene_count": 3,
            "polish": False,
            "use_brand": False,
            "auto_render": True,
        }
    )
    assert calls == ["bgm", "plain"]
    assert result["ok"] is True and result["error"] == ""
    steps = {step["key"]: step for step in result["steps"]}
    assert steps["bgm"]["status"] == "failed" and "已自动去除 BGM" in steps["bgm"]["detail"]
    assert steps["render"]["status"] == "done" and "已自动去除不可用 BGM" in steps["render"]["detail"]
    assert result["automation"]["bgm"] is None
    assert "bgm" not in result["storyboard"]
    assert result["job"]["ok"] is True


def test_auto_and_optimize_http_endpoints(monkeypatch):
    fake_auto = {
        "ok": True,
        "brief": {"product": "控油散粉"},
        "storyboard": _fake_generated_storyboard(),
        "steps": [{"key": "plan", "name": "AI 理解需求", "status": "done", "detail": "ok"}],
        "automation": {"brand": None, "voice": None, "bgm": None, "polished": False, "fixed": []},
        "preflight": {"ok": True, "publishable": True, "verdict": "可直接投放"},
        "job": None,
        "suggestions": [],
        "error": "",
    }
    captured = {}

    def fake_auto_produce(payload, owner=""):
        captured["auto_payload"] = payload
        return fake_auto

    monkeypatch.setattr(video_auto, "auto_produce", fake_auto_produce)
    with TestClient(app) as client:
        res = client.post(
            "/video-render/auto-produce",
            json={
                "prompt": "控油散粉，通勤女生，第二件半价",
                "platform": "auto",
                "brand_id": "auto",
                "polish": True,
                "auto_render": False,
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["ok"] is True and body["steps"][0]["key"] == "plan"
        assert captured["auto_payload"]["prompt"].startswith("控油散粉")
        assert captured["auto_payload"]["auto_render"] is False

        def raising_auto(payload, owner=""):
            raise VideoScriptError("AI 生成分镜失败，模型暂时不可用")

        monkeypatch.setattr(video_auto, "auto_produce", raising_auto)
        bad = client.post("/video-render/auto-produce", json={"prompt": "控油散粉"})
        assert bad.status_code == 400 and "模型暂时不可用" in bad.json()["detail"]

    fake_optimize_result = {
        "ok": True,
        "storyboard": _fake_generated_storyboard(),
        "summary": "已优化",
        "changes": ["第 1 镜标题：A → B"],
        "mode": "optimize",
        "compliance_before": 0,
        "compliance_after": 0,
        "compliance": {"hits": [], "total": 0},
        "model": "fake",
        "usage": {},
    }

    def fake_optimize(payload, owner=""):
        captured["opt_payload"] = payload
        return fake_optimize_result

    monkeypatch.setattr(video_script, "optimize_storyboard", fake_optimize)
    with TestClient(app) as client:
        res = client.post(
            "/video-render/storyboard/optimize",
            json={"storyboard": _raw_storyboard(), "mode": "optimize", "instruction": "更有节奏"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["summary"] == "已优化"
        assert captured["opt_payload"]["instruction"] == "更有节奏"

        def raising_optimize(payload, owner=""):
            raise VideoScriptError("当前分镜校验未通过")

        monkeypatch.setattr(video_script, "optimize_storyboard", raising_optimize)
        bad = client.post(
            "/video-render/storyboard/optimize",
            json={"storyboard": _raw_storyboard(), "mode": "fix"},
        )
        assert bad.status_code == 400 and "校验未通过" in bad.json()["detail"]
