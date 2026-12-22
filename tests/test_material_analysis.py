"""素材分析测试：素材库、上传与分析评分、关键帧/镜头切分、分镜还原、保存/删除与 HTTP 接口。"""

import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.core import material_ai, material_analysis, video_render, video_studio
from app.main import app

TINY = {"width": 180, "height": 320, "fps": 15}


@pytest.fixture(autouse=True)
def _material_dirs(tmp_path, monkeypatch):
    """所有素材与渲染产物写到临时目录，不碰项目 config/ 下的真实数据。"""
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

    material_root = tmp_path / "materials"
    upload_dir = material_root / "uploads"
    frame_dir = material_root / "frames"
    analysis_dir = material_root / "analysis"
    material_root.mkdir(parents=True)
    upload_dir.mkdir()
    frame_dir.mkdir()
    analysis_dir.mkdir()
    monkeypatch.setattr(material_analysis, "MATERIAL_ROOT", material_root)
    monkeypatch.setattr(material_analysis, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(material_analysis, "FRAME_DIR", frame_dir)
    monkeypatch.setattr(material_analysis, "ANALYSIS_DIR", analysis_dir)
    monkeypatch.setattr(material_analysis, "INDEX_FILE", material_root / "index.json")
    return {
        "root": root,
        "storyboards": storyboards,
        "assets": assets,
        "output": output,
        "materials": material_root,
    }


def _tiny_storyboard(name: str = "素材测试_投流A"):
    return {
        "name": name,
        **TINY,
        "scenes": [
            {
                "duration": 0.5,
                "color": "#101828",
                "title": "夏天出油到反光？",
                "subtitle": "3 秒看懂油皮救星",
                "transition": "fade",
            },
            {
                "duration": 0.5,
                "color": "#0F766E",
                "title": "控油 12 小时",
                "subtitle": "实测通勤一整天",
            },
        ],
    }


def _make_image_bytes(width: int = 1080, height: int = 1920, colorful: bool = True) -> bytes:
    if colorful:
        image = Image.new("RGB", (width, height), (30, 120, 220))
        draw = ImageDraw.Draw(image)
        for x in range(0, width, 60):
            draw.line([(x, 0), (x, height)], fill=(255, 220, 80), width=3)
        draw.rectangle([width // 5, height // 4, width * 4 // 5, height * 3 // 4], fill=(240, 80, 60))
        draw.text((width // 3, height // 8), "TEST MATERIAL", fill=(255, 255, 255))
    else:
        image = Image.new("RGB", (width, height), (0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _render_demo_to_output(name: str = "素材测试_投流A") -> tuple[str, str]:
    manifest = video_render.render_batch([_tiny_storyboard(name)], max_workers=1)
    item = manifest["items"][0]
    assert item["ok"] is True
    return manifest["job_id"], item["file"]


# ---------------------------------------------------------------- 素材库发现与读取
def test_render_outputs_are_discovered_as_readonly_materials():
    job_id, filename = _render_demo_to_output("发现成片")
    listing = material_analysis.list_materials()
    summary = listing["summary"]
    assert summary["total"] == 1 and summary["render"] == 1 and summary["upload"] == 0
    item = listing["items"][0]
    assert item["source"] == "render" and item["readonly"] is True
    assert item["name"] == filename and item["job_id"] == job_id
    assert item["analyzed"] is False and item["score"] is None
    assert item["download_url"] == f"/materials/{item['id']}/file"

    # 未分析时只返回基础信息；分析后再取会命中缓存
    detail = material_analysis.get_material(item["id"])
    assert detail["analysis"] is None and detail["material"]["analyzed"] is False
    analyzed = material_analysis.analyze_material(item["id"])
    assert analyzed["analysis"]["kind"] == "video"
    cached = material_analysis.get_material(item["id"])
    assert cached["material"]["analyzed"] is True
    assert cached["analysis"]["score"] == analyzed["analysis"]["score"]

    # 过滤条件
    assert material_analysis.list_materials(source="upload")["items"] == []
    assert material_analysis.list_materials(kind="image")["items"] == []
    assert len(material_analysis.list_materials(source="render", kind="video")["items"]) == 1
    assert material_analysis.list_materials(keyword="不存在")["items"] == []


# ---------------------------------------------------------------- 视频分析
def test_analyze_render_video_uses_source_storyboard_and_scores():
    job_id, _filename = _render_demo_to_output("分析成片")
    item = material_analysis.list_materials()["items"][0]
    result = material_analysis.analyze_material(item["id"], force=True)
    analysis = result["analysis"]

    assert 0 <= analysis["score"] <= 100 and analysis["grade"]
    labels = [dim["label"] for dim in analysis["dimensions"]]
    assert labels == ["规格合规", "画面质量", "音频表现", "剪辑节奏", "时长适配"]
    assert all(0 <= dim["score"] <= 100 for dim in analysis["dimensions"])
    assert analysis["probe"]["width"] == TINY["width"] and analysis["probe"]["height"] == TINY["height"]
    assert analysis["probe"]["video_codec"] == "h264"
    assert analysis["audio"]["has_audio"] is True
    assert len(analysis["visual"]["keyframes"]) >= 3
    assert all(frame["url"].startswith(f"/materials/{item['id']}/frames/k") for frame in analysis["visual"]["keyframes"])
    assert analysis["visual"]["keyframes"][0]["contrast"] > 0
    assert analysis["shots"]["count"] >= 1 and analysis["shots"]["scenes"]
    # 复用源分镜时按镜长逐镜抽预览帧，不再所有镜头共用同一张关键帧
    scene_items = analysis["shots"]["scenes"]
    assert len(scene_items) == 2
    assert [scene["frame_url"] for scene in scene_items] == [
        f"/materials/{item['id']}/frames/s0",
        f"/materials/{item['id']}/frames/s1",
    ]
    assert all(scene["frame_url"] != analysis["visual"]["keyframes"][0]["url"] for scene in scene_items)
    assert analysis["validation"]["checks"]
    assert analysis["render"]["job_id"] == job_id

    # 渲染任务 sidecar 保留了源分镜，还原时直接复用（两镜纯色背景仍为 color 场景）
    draft = analysis["storyboard_draft"]
    assert draft is not None and analysis["storyboard_errors"] == []
    assert analysis["storyboard_renderable"] is True
    assert len(draft["scenes"]) == 2
    assert draft["scenes"][0]["color"] == "#101828"
    assert draft["scenes"][0]["title"] == "夏天出油到反光？"
    checked = video_render.validate_storyboard(draft)
    assert checked["ok"] is True

    assert material_analysis.material_frame_path(item["id"], "s0") is not None
    assert material_analysis.material_frame_path(item["id"], "s1") is not None
    assert material_analysis.material_frame_path(item["id"], "thumb") is not None
    assert material_analysis.material_frame_path(item["id"], "k0") is not None
    assert material_analysis.material_frame_path(item["id"], "../secret") is None
    assert material_analysis.material_frame_path(item["id"], "x99") is None
    resolved = material_analysis.material_file_path(item["id"])
    assert resolved is not None and resolved[1] == "video/mp4"
    # 渲染成片不可通过素材分析删除
    with pytest.raises(material_analysis.MaterialError, match="渲染成片"):
        material_analysis.delete_material(item["id"])


def test_upload_video_reconstructs_renderable_storyboard():
    job_dir = video_render.OUTPUT_DIR
    manifest = video_render.render_batch([_tiny_storyboard("上传源视频")], max_workers=1)
    video_path = job_dir / manifest["job_id"] / manifest["items"][0]["file"]
    with video_path.open("rb") as handle:
        uploaded = material_analysis.upload_material("复刻素材.mp4", handle)
    material = uploaded["material"]
    analysis = uploaded["analysis"]
    assert material["source"] == "upload" and material["kind"] == "video"
    assert material["name"] == "复刻素材.mp4"
    assert analysis["shots"]["count"] >= 1
    assert analysis["storyboard_renderable"] is True, analysis["storyboard_errors"]
    draft = analysis["storyboard_draft"]
    assert draft["width"] == TINY["width"] and draft["height"] == TINY["height"]
    assert draft["scenes"] and draft["scenes"][0]["image"].startswith("materials/")
    # 还原分镜可直接提交视频渲染
    rendered = video_render.render_single(draft)
    assert rendered["summary"]["ok"] == 1, rendered["items"][0].get("error")
    assert material_analysis.material_frame_path(material["id"], "s0") is not None
    # 删除后素材、抽帧、缓存与渲染资产一并清理
    material_analysis.delete_material(material["id"])
    with pytest.raises(material_analysis.MaterialError, match="不存在"):
        material_analysis.get_material(material["id"])
    assert not (video_render.ASSET_DIR / "materials").exists() or not list(
        (video_render.ASSET_DIR / "materials").glob(f"{material['id']}*")
    )


# ---------------------------------------------------------------- 图片分析
def test_upload_image_analysis_save_storyboard_and_delete():
    uploaded = material_analysis.upload_material("主图素材.png", io.BytesIO(_make_image_bytes()))
    material, analysis = uploaded["material"], uploaded["analysis"]
    assert material["kind"] == "image" and material["source"] == "upload"
    assert material["width"] == 1080 and material["height"] == 1920
    assert [dim["label"] for dim in analysis["dimensions"]] == ["规格适配", "画面质量"]
    assert analysis["score"] >= 60
    assert analysis["storyboard_renderable"] is True, analysis["storyboard_errors"]
    assert analysis["storyboard_draft"]["scenes"][0]["image"].startswith("materials/")
    assert material_analysis.material_frame_path(material["id"], "thumb") is not None
    assert material_analysis.material_file_path(material["id"])[1] == "image/png"

    # 默认保存：使用草稿自带名称（不再退化成 material）
    saved = material_analysis.save_storyboard(material["id"])
    assert saved["name"] == "素材图_主图素材"
    assert (video_render.STORYBOARD_DIR / f"{saved['name']}.json").is_file()

    # 自定义名称 + 前端编辑后的分镜（修改标题）
    edited = json.loads(json.dumps(analysis["storyboard_draft"]))
    edited["name"] = "自定义标题分镜"
    edited["scenes"][0]["title"] = "限时直降 100 元"
    saved2 = material_analysis.save_storyboard(material["id"], "我的分镜", storyboard=edited)
    assert saved2["name"] == "我的分镜" and saved2["storyboard"]["scenes"][0]["title"] == "限时直降 100 元"
    assert (video_render.STORYBOARD_DIR / "我的分镜.json").is_file()
    # 同名再次保存自动追加序号
    saved3 = material_analysis.save_storyboard(material["id"], "我的分镜", storyboard=edited)
    assert saved3["name"] == "我的分镜_2"
    # Windows 保留名不会被写成设备名
    reserved = material_analysis.save_storyboard(material["id"], "CON", storyboard=edited)
    assert reserved["name"] == "_CON" and (video_render.STORYBOARD_DIR / "_CON.json").is_file()

    # 非法分镜不落盘
    with pytest.raises(material_analysis.MaterialError, match="分镜校验未通过"):
        material_analysis.save_storyboard(material["id"], "坏分镜", storyboard={"scenes": []})

    # 已保存的分镜引用了该素材背景：删除素材时保留资产，已保存分镜仍可校验并渲染
    deleted = material_analysis.delete_material(material["id"])
    asset_name = f"{material['id']}.png"
    assert deleted["assets_kept"] == [asset_name]
    assert (video_render.ASSET_DIR / "materials" / asset_name).is_file()
    assert video_render.validate_storyboard(saved2["storyboard"])["ok"] is True
    assert material_analysis.list_materials()["summary"]["total"] == 0


def test_delete_material_cleans_unreferenced_assets():
    first = material_analysis.upload_material("未引用.png", io.BytesIO(_make_image_bytes()))
    material_id = first["material"]["id"]
    asset = video_render.ASSET_DIR / "materials" / f"{material_id}.png"
    assert asset.is_file()
    deleted = material_analysis.delete_material(material_id)
    assert deleted["assets_kept"] == []
    assert not asset.exists()


def test_analyze_dark_low_res_image_reports_issues():
    uploaded = material_analysis.upload_material(
        "暗图.png", io.BytesIO(_make_image_bytes(160, 240, colorful=False))
    )
    analysis = uploaded["analysis"]
    texts = "；".join(issue["text"] for issue in analysis["issues"])
    assert "过暗" in texts and "分辨率" in texts
    assert analysis["score"] < 60 and analysis["grade"] == "待优化"
    assert analysis["suggestions"]
    # 分镜草稿尺寸会被收敛到合法范围（偶数且 ≥180）
    draft = analysis["storyboard_draft"]
    assert draft["width"] >= 180 and draft["height"] >= 180
    assert draft["width"] % 2 == 0 and draft["height"] % 2 == 0


# ---------------------------------------------------------------- 上传校验
def test_upload_validation_errors(monkeypatch):
    with pytest.raises(material_analysis.MaterialError, match="不支持的素材格式"):
        material_analysis.upload_material("script.exe", io.BytesIO(b"MZ"))
    with pytest.raises(material_analysis.MaterialError, match="上传文件为空"):
        material_analysis.upload_material("空.png", io.BytesIO(b""))
    with pytest.raises(material_analysis.MaterialError, match="图片无法解析"):
        material_analysis.upload_material("坏图.png", io.BytesIO(b"not an image"))
    with pytest.raises(material_analysis.MaterialError, match="无法解析视频时长|视频无法解析"):
        material_analysis.upload_material("坏视频.mp4", io.BytesIO(b"not a video"))
    # 超过体积限制（按类型分别限制）
    monkeypatch.setattr(material_analysis, "MAX_IMAGE_BYTES", 512)
    with pytest.raises(material_analysis.MaterialError, match="图片超过"):
        material_analysis.upload_material("大图.png", io.BytesIO(_make_image_bytes(200, 200)))
    monkeypatch.setattr(material_analysis, "MAX_VIDEO_BYTES", 128)
    with pytest.raises(material_analysis.MaterialError, match="视频超过"):
        material_analysis.upload_material("大视频.mp4", io.BytesIO(b"0" * 512))
    # 失败的上传不落索引
    assert material_analysis.list_materials()["summary"]["total"] == 0
    assert list(material_analysis.UPLOAD_DIR.iterdir()) == []


def test_upload_long_video_rejected(monkeypatch):
    _job_id, filename = _render_demo_to_output("时长限制")
    video_path = next(video_render.OUTPUT_DIR.glob("vr_*")) / filename
    monkeypatch.setattr(material_analysis, "MAX_VIDEO_DURATION_SEC", 0.3)
    with video_path.open("rb") as handle:
        with pytest.raises(material_analysis.MaterialError, match="超过上限"):
            material_analysis.upload_material("过长.mp4", handle)


# ---------------------------------------------------------------- 工具函数
def test_segments_and_frame_fitting_helpers():
    segments = material_analysis._segments_from_cuts([0.8, 1.6, 2.4, 3.2, 4.0], 5.0)
    assert len(segments) <= material_analysis.MAX_ANALYZE_SCENES
    assert segments[0][0] == 0.0 and abs(segments[-1][1] - 5.0) < 0.01
    long_segments = material_analysis._split_long_segments([(0.0, 75.0)], 75.0)
    assert all(
        video_render.MIN_SCENE_DURATION <= end - start <= video_render.MAX_SCENE_DURATION
        for start, end in long_segments
    )
    assert len(long_segments) <= video_render.MAX_SCENES

    width, height = material_analysis._fit_frame_size(4000, 3001)
    assert width <= video_render.MAX_SIDE and height <= video_render.MAX_SIDE
    assert width % 2 == 0 and height % 2 == 0 and width > height
    tiny_w, tiny_h = material_analysis._fit_frame_size(100, 200)
    assert tiny_w >= video_render.MIN_SIDE and tiny_h >= video_render.MIN_SIDE
    assert material_analysis._fit_frame_size(0, 0) == (
        video_render.DEFAULT_WIDTH,
        video_render.DEFAULT_HEIGHT,
    )
    assert material_analysis._fit_fps(0) == video_render.DEFAULT_FPS
    assert material_analysis._fit_fps(5) == video_render.MIN_FPS
    assert material_analysis._fit_fps(120) == video_render.MAX_FPS
    assert material_analysis._grade_for(95) == "优秀"
    assert material_analysis._grade_for(76) == "良好"
    assert material_analysis._grade_for(61) == "一般"
    assert material_analysis._grade_for(10) == "待优化"


# ---------------------------------------------------------------- HTTP 接口
def test_materials_api_flow():
    with TestClient(app) as client:
        status = client.get("/materials/status")
        assert status.status_code == 200 and status.json()["ready"] is True

        listing = client.get("/materials")
        assert listing.status_code == 200
        assert listing.json()["summary"]["total"] == 0
        assert ".mp4" in listing.json()["limits"]["video_extensions"]
        assert client.get("/materials?source=bad").status_code == 400
        assert client.get("/materials?kind=bad").status_code == 400

        upload = client.post(
            "/materials/upload",
            files={"file": ("接口主图.png", _make_image_bytes(720, 1280), "image/png")},
        )
        assert upload.status_code == 200, upload.text
        body = upload.json()
        material = body["material"]
        material_id = material["id"]
        assert body["analysis"]["kind"] == "image" and material["analyzed"] is True

        detail = client.get(f"/materials/{material_id}")
        assert detail.status_code == 200 and detail.json()["analysis"]["score"] >= 0
        assert client.get("/materials/u_not_exist_00").status_code == 404

        file_resp = client.get(f"/materials/{material_id}/file")
        assert file_resp.status_code == 200
        assert file_resp.headers["content-type"].startswith("image/png")
        thumb = client.get(f"/materials/{material_id}/frames/thumb")
        assert thumb.status_code == 200 and thumb.headers["content-type"].startswith("image/jpeg")
        assert client.get(f"/materials/{material_id}/frames/bad").status_code == 404

        analyzed = client.post(f"/materials/{material_id}/analyze", params={"force": "true"})
        assert analyzed.status_code == 200 and analyzed.json()["analysis"]["score"] >= 0
        assert client.post("/materials/u_not_exist_00/analyze").status_code == 400

        draft = body["analysis"]["storyboard_draft"]
        edited = json.loads(json.dumps(draft))
        edited["scenes"][0]["title"] = "接口编辑标题"
        saved = client.post(
            f"/materials/{material_id}/storyboard/save",
            json={"name": "接口保存分镜", "storyboard": edited},
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["path"] == "config/video_render/storyboards/接口保存分镜.json"
        saved_file = video_render.STORYBOARD_DIR / "接口保存分镜.json"
        assert saved_file.is_file()

        # 用保存的分镜走视频渲染接口，成片自动进入素材库
        rendered = client.post("/video-render/render", json={"storyboard": saved_body["storyboard"]})
        assert rendered.status_code == 200, rendered.text
        render_body = rendered.json()
        assert render_body["ok"] is True
        render_item = render_body["items"][0]
        assert client.get(render_item["download_url"]).status_code == 200

        after_render = client.get("/materials").json()
        assert after_render["summary"]["total"] == 2
        assert after_render["summary"]["render"] == 1 and after_render["summary"]["upload"] == 1

        render_material = next(item for item in after_render["items"] if item["source"] == "render")
        render_analyzed = client.post(f"/materials/{render_material['id']}/analyze")
        assert render_analyzed.status_code == 200
        assert render_analyzed.json()["analysis"]["render"]["job_id"] == render_body["job_id"]
        # 渲染成片不可删除
        assert client.delete(f"/materials/{render_material['id']}").status_code == 400

        deleted = client.delete(f"/materials/{material_id}")
        assert deleted.status_code == 200 and deleted.json()["ok"] is True
        assert client.get(f"/materials/{material_id}").status_code == 404
        assert client.delete(f"/materials/{material_id}").status_code == 400

        upload_kwargs = {"files": {"file": ("纯文本.txt", b"hello", "text/plain")}}
        assert client.post("/materials/upload", **upload_kwargs).status_code == 400


# ---------------------------------------------------------------- 上传准入判定 & AI 审查/修复
def _good_probe(**overrides):
    probe = {
        "ok": True,
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "duration": 12.0,
        "video_codec": "h264",
        "pix_fmt": "yuv420p",
        "audio_codec": "aac",
        "has_audio": True,
    }
    probe.update(overrides)
    return probe


def test_upload_check_marks_clear_pass_after_ai_review():
    storyboard = {
        "scenes": [
            {"duration": 6, "title": "清爽控油", "subtitle": "通勤实测"},
            {"duration": 6, "title": "日常护肤步骤"},
        ]
    }
    check = material_analysis.build_upload_check(
        _good_probe(),
        {"ok": True, "errors": [], "warnings": []},
        {"has_audio": True, "silent": False},
        size_bytes=8 * 1024 * 1024,
        ext=".mp4",
        storyboard=storyboard,
    )
    assert check["platform"] == "douyin"
    assert check["can_upload"] is True
    assert check["status"] == "warn"  # 尚未做 AI 画面合规检测，提示补检
    assert [p["id"] for p in check["platforms"]] == ["douyin", "qianchuan", "tencent", "kuaishou"]
    douyin = check["platforms"][0]
    assert douyin["blockers"] == []
    assert [item["code"] for item in douyin["warnings"]] == ["ai_review_pending"]
    assert "未发现广告法高风险用语" in check["content_scan"]["message"]

    reviewed = material_analysis.build_upload_check(
        _good_probe(),
        {"ok": True, "errors": [], "warnings": []},
        {"has_audio": True, "silent": False},
        size_bytes=8 * 1024 * 1024,
        ext=".mp4",
        storyboard=storyboard,
        ai_compliance={
            "reviewed_at": "2026-12-22T15:00:00+08:00",
            "risk_level": "none",
            "compliance_score": 96,
            "summary": "未发现明显风险",
            "issues": [],
        },
    )
    assert reviewed["status"] == "pass" and reviewed["can_upload"] is True
    assert reviewed["status_label"] == "可直接上传"
    assert all(p["status"] == "pass" for p in reviewed["platforms"])


def test_upload_check_blocks_spec_and_compliance_with_fix_hints():
    bad_probe = _good_probe(
        width=640, height=360, duration=3.0, fps=15, video_codec="vp9", audio_codec="mp3"
    )
    storyboard = {
        "scenes": [
            {"duration": 3, "title": "全网最低价", "subtitle": "手慢无"},
        ]
    }
    check = material_analysis.build_upload_check(
        bad_probe,
        {"ok": True, "errors": [], "warnings": []},
        {"has_audio": True, "silent": False},
        size_bytes=420 * 1024 * 1024,
        ext=".webm",
        storyboard=storyboard,
    )
    assert check["status"] == "blocked" and check["can_upload"] is False
    douyin = check["platforms"][0]
    blocker_codes = {item["code"] for item in douyin["blockers"]}
    assert {"aspect", "resolution", "duration_short", "compliance_term"} <= blocker_codes
    compliance_items = [item for item in douyin["blockers"] if item["code"] == "compliance_term"]
    assert all(item["category"] == "compliance" and item["fix_type"] == "ai_fix" for item in compliance_items)
    assert any(item["word"] in {"全网最低", "最低价"} for item in compliance_items)
    warning_codes = {item["code"] for item in douyin["warnings"]}
    assert {"fps_low", "codec", "ext", "audio_codec", "file_size_near"} <= warning_codes
    # 腾讯上限 200MB：260MB 直接成为阻断项
    tencent = next(p for p in check["platforms"] if p["id"] == "tencent")
    assert "file_size" in {item["code"] for item in tencent["blockers"]}

    reviewed = material_analysis.build_upload_check(
        _good_probe(),
        {"ok": True, "errors": [], "warnings": []},
        {"has_audio": True, "silent": False},
        size_bytes=8 * 1024 * 1024,
        ext=".mp4",
        storyboard=storyboard,
        ai_compliance={
            "reviewed_at": "2026-12-22T15:00:00+08:00",
            "risk_level": "high",
            "compliance_score": 40,
            "summary": "画面有二维码和极限词",
            "issues": [
                {
                    "id": "ai_1",
                    "category": "contact",
                    "severity": "error",
                    "title": "画面出现二维码",
                    "evidence": "第 2 帧右侧有二维码",
                    "advice": "删除二维码",
                    "word": "",
                    "fix_type": "manual",
                    "fixable": False,
                }
            ],
        },
    )
    ai_items = [item for item in reviewed["platforms"][0]["blockers"] if item.get("ai_issue_id") == "ai_1"]
    assert ai_items and ai_items[0]["fix_type"] == "manual" and ai_items[0]["category"] == "compliance"


def test_material_ai_normalize_review_marks_fixable_by_source():
    parsed = {
        "risk_level": "high",
        "compliance_score": 95,  # 有关键阻断项时应被压到 60 以下
        "summary": "发现极限词与二维码",
        "issues": [
            {
                "category": "ad_law",
                "severity": "error",
                "title": "广告法极限词",
                "evidence": "第 1 帧标题出现「全网最低价」",
                "word": "全网最低价",
                "advice": "改为客观描述",
                "frame": 1,
                "time": 0.5,
            },
            {
                "category": "contact",
                "severity": "warn",
                "title": "画面出现二维码",
                "evidence": "第 3 帧右下角有二维码",
                "advice": "删除二维码",
            },
        ],
    }
    render_review = material_ai.normalize_review(
        parsed, source="render", storyboard_text="全网最低价 立即抢购", frame_count=6, model="vis"
    )
    assert render_review["risk_level"] == "high" and render_review["compliance_score"] <= 60
    assert render_review["issues"][0]["fixable"] is True
    assert render_review["issues"][0]["fix_type"] == "ai_fix"
    assert render_review["issues"][1]["fixable"] is False
    assert render_review["issues"][1]["fix_type"] == "manual"

    upload_review = material_ai.normalize_review(
        parsed, source="upload", storyboard_text="", frame_count=6, model="vis"
    )
    assert upload_review["issues"][0]["fixable"] is False
    assert upload_review["issues"][0]["category_label"] == "广告法极限词"
    empty_review = material_ai.normalize_review(
        {"risk_level": "none", "summary": "ok", "issues": []},
        source="upload",
        storyboard_text="",
        frame_count=4,
    )
    assert empty_review["risk_level"] == "none" and empty_review["compliance_score"] == 96


def test_material_ai_technical_fixes_adjust_size_fps_and_duration():
    storyboard = {
        "version": video_render.SCHEMA_VERSION,
        "name": "规格修复测试",
        "width": 1920,
        "height": 1080,
        "fps": 15,
        "scenes": [
            {"duration": 20.0, "color": "#111827", "title": f"镜头 {index}"}
            for index in range(4)
        ],
    }
    preset = video_studio.get_platform("douyin")
    changes, notes, handled = material_ai._apply_technical_fixes(
        storyboard,
        preset,
        [{"code": "aspect"}, {"code": "fps_low"}, {"code": "duration_tip_long"}],
    )
    assert storyboard["width"] == 1080 and storyboard["height"] == 1920
    assert storyboard["fps"] == 24
    total = sum(float(scene["duration"]) for scene in storyboard["scenes"])
    assert abs(total - 30.0) < 0.25
    assert len(changes) == 3
    assert {"aspect", "fps_low", "duration_tip_long"} <= handled
    assert notes  # 画幅裁切提醒
    assert video_render.validate_storyboard(storyboard)["ok"] is True


def test_material_ai_fix_material_deterministic_writeback_without_model():
    _job_id, _filename = _render_demo_to_output("确定性修复")
    item = material_analysis.list_materials()["items"][0]
    analyzed = material_analysis.analyze_material(item["id"], force=True)
    assert analyzed["material"]["upload_status"] == "blocked"
    before = analyzed["analysis"]["upload_check"]["platforms"][0]
    assert {"resolution", "duration_short"} <= {entry["code"] for entry in before["blockers"]}

    fixed = material_ai.fix_material(item["id"], platform="douyin")
    assert fixed["ok"] is True and fixed["ai_called"] is False
    draft = fixed["storyboard"]
    assert draft["width"] == 1080 and draft["height"] == 1920 and draft["fps"] == 24
    assert abs(sum(float(scene["duration"]) for scene in draft["scenes"]) - 6.0) < 0.2
    assert fixed["changes"]
    # 原视频文件尚未改变：准入仍阻断，但相关项已标记「已在草稿修改 · 待重新渲染」
    after = fixed["upload_check"]["platforms"][0]
    assert after["can_upload"] is False
    assert after["draft_fixed"] is True and fixed["upload_check"]["pending_rerender"] is True
    blocker_codes = {entry["code"] for entry in after["blockers"]}
    assert {"resolution", "duration_short"} <= blocker_codes
    assert all(entry.get("fixed_in_draft") for entry in after["blockers"])
    # 用修复后的分镜重新渲染，新成片重新分析后即可通过上传准入
    rendered = video_render.render_single(draft)
    assert rendered["summary"]["ok"] == 1, rendered["items"][0].get("error")
    new_item = next(
        entry
        for entry in material_analysis.list_materials()["items"]
        if entry["source"] == "render" and entry["job_id"] == rendered["job_id"]
    )
    new_analysis = material_analysis.analyze_material(new_item["id"], force=True)["analysis"]
    new_check = new_analysis["upload_check"]["platforms"][0]
    assert new_check["blockers"] == [] and new_check["can_upload"] is True
    assert new_check["status"] == "warn"  # 仅剩待做 AI 视觉合规检测的提示
    # 缓存已更新：再次取原素材详情能看到修复后的分镜草稿与草稿修改标记
    fresh = material_analysis.get_material(item["id"])
    assert fresh["analysis"]["storyboard_draft"]["width"] == 1080
    assert fresh["analysis"]["upload_check"]["platforms"][0]["draft_fixed"] is True


def test_material_ai_fix_single_issue_only_marks_selected_issue(monkeypatch):
    _job_id, _filename = _render_demo_to_output("单条修复范围")
    item = material_analysis.list_materials()["items"][0]
    material_analysis.analyze_material(item["id"], force=True)
    desc = material_analysis._resolve_material(item["id"])
    analysis = material_analysis.get_material(item["id"])["analysis"]
    analysis["ai_compliance"] = material_ai.normalize_review(
        {
            "risk_level": "high",
            "issues": [
                {
                    "id": "ai_1",
                    "category": "misleading",
                    "severity": "error",
                    "title": "画面问题一",
                    "evidence": "第 1 帧疑似夸大",
                    "advice": "改写第一处文案",
                },
                {
                    "id": "ai_2",
                    "category": "ad_law",
                    "severity": "error",
                    "title": "画面问题二",
                    "evidence": "第 2 帧疑似极限词",
                    "advice": "改写第二处文案",
                },
            ],
        },
        source="render",
        storyboard_text="",
        frame_count=2,
        model="vis",
    )
    material_analysis.refresh_upload_check(desc, analysis)
    material_analysis._store_cached_analysis(desc["id"], desc, analysis)
    before = material_analysis.get_material(item["id"])["analysis"]["upload_check"]["platforms"][0]
    assert {entry.get("ai_issue_id") for entry in before["blockers"]} >= {"ai_1", "ai_2"}

    captured: dict = {}

    def fake_optimize(payload, owner=""):
        captured.update(payload)
        return {
            "storyboard": payload["storyboard"],
            "changes": ["按选中问题改写画面文案"],
            "summary": "已改写选中的问题",
            "model": "test-model",
            "usage": {"total_tokens": 12},
        }

    monkeypatch.setattr(material_ai.video_script, "optimize_storyboard", fake_optimize)
    fixed = material_ai.fix_material(item["id"], platform="douyin", issue_ids=["ai_1"])
    assert fixed["ai_called"] is True
    assert "画面问题一" in captured["instruction"] and "画面问题二" not in captured["instruction"]
    flags = {issue["id"]: issue["fixed_in_draft"] for issue in fixed["detail"]["analysis"]["ai_compliance"]["issues"]}
    assert flags == {"ai_1": True, "ai_2": False}
    after = fixed["upload_check"]["platforms"][0]
    blocker_flags = {entry.get("ai_issue_id"): entry.get("fixed_in_draft") for entry in after["blockers"]}
    assert blocker_flags.get("ai_1") is True and blocker_flags.get("ai_2") is False


def test_material_ai_endpoints_validate_kind_without_model_calls():
    uploaded = material_analysis.upload_material("AI接口图片.png", io.BytesIO(_make_image_bytes(720, 1280)))
    material_id = uploaded["material"]["id"]
    with TestClient(app) as client:
        review = client.post(f"/materials/{material_id}/ai-review", json={"platform": "douyin"})
        assert review.status_code == 400 and "仅视频" in review.json()["detail"]
        fix = client.post(f"/materials/{material_id}/ai-fix", json={"platform": "douyin"})
        assert fix.status_code == 400 and "仅视频" in fix.json()["detail"]
        assert client.post("/materials/u_not_exist_00/ai-review").status_code == 400
        assert client.post("/materials/u_not_exist_00/ai-fix").status_code == 400
