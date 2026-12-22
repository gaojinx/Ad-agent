"""视频工坊第五阶段测试：品牌包（Logo/主色/水印/免责声明/片尾）、品牌预设与素材库。"""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core import video_brand, video_render, video_studio
from app.core.video_render import VideoRenderError
from app.main import app

TINY = {"width": 180, "height": 320, "fps": 15}


def _png_bytes(size=(80, 40), color=(255, 80, 0, 255)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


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
    for env in ("VIDEO_TTS_API_BASE", "VIDEO_TTS_API_KEY", "VIDEO_TTS_MODEL", "VIDEO_TTS_VOICE"):
        monkeypatch.delenv(env, raising=False)
    return {"root": root, "assets": assets}


def _brand_storyboard(**brand_overrides):
    brand = {
        "preset_id": "br_demo",
        "logo": "logo.png",
        "logo_position": "top-left",
        "logo_scale": 0.15,
        "logo_opacity": 0.9,
        "watermark_text": "官方旗舰店",
        "watermark_opacity": 0.25,
        "brand_color": "#0f766e",
        "disclaimer": "效果因人而异，具体以实际使用为准",
        "outro": {
            "title": "关注我们",
            "subtitle": "点击左下角领券",
            "voiceover": "",
            "duration": 1.2,
        },
    }
    brand.update(brand_overrides)
    return {
        "name": "品牌包小分镜",
        **TINY,
        "brand": brand,
        "scenes": [
            {"duration": 0.6, "color": "#101828", "title": "清爽控油", "subtitle": "一罐搞定"},
        ],
    }


def test_brand_validation_outro_and_render(_dirs):
    (_dirs["assets"] / "logo.png").write_bytes(_png_bytes())

    checked = video_render.validate_storyboard(_brand_storyboard())
    assert checked["ok"] is True, checked["errors"]
    spec = checked["storyboard"]
    assert len(spec["scenes"]) == 2
    outro = spec["scenes"][-1]
    assert outro["id"] == "outro" and outro["generated_outro"] is True
    assert outro["title"] == "关注我们" and outro["subtitle"] == "点击左下角领券"
    assert outro["transition"] == "fade" and outro["color"] == "#0F766E"
    assert spec["total_duration"] == pytest.approx(1.8)
    assert spec["brand"]["logo_path"].endswith("logo.png")
    assert spec["brand"]["brand_color"] == "#0F766E"
    assert spec["brand"]["brand_color_rgb"] == (15, 118, 110)

    public = video_render._public_storyboard(spec)
    assert public["brand"]["has_logo"] is True
    assert "logo_path" not in public["brand"]
    assert public["brand"]["outro"]["title"] == "关注我们"
    assert public["scenes"][-1].get("generated_outro") is True

    source = video_render._source_storyboard(spec)
    assert len(source["scenes"]) == 1 and "generated_outro" not in source["scenes"][0]
    assert source["scenes"][0]["color"] == "#101828"
    assert source["brand"]["logo"].endswith("logo.png")
    assert source["brand"]["outro"]["title"] == "关注我们"
    assert source["brand"]["brand_color"] == "#0F766E"

    # 还原出的源分镜可以再次校验并继续追加片尾，不会把片尾当普通分镜重复保存
    checked_again = video_render.validate_storyboard(source)
    assert checked_again["ok"] is True
    assert len(checked_again["storyboard"]["scenes"]) == 2

    manifest = video_render.render_single(_brand_storyboard())
    item = manifest["items"][0]
    assert item["ok"] is True, item.get("error")
    assert item["render"]["target_duration"] == pytest.approx(1.8)
    assert item["render"]["scenes"] == 2
    assert item["validation"]["ok"] is True
    assert item["storyboard"]["brand"]["has_logo"] is True
    assert item["storyboard"]["brand"]["watermark_text"] == "官方旗舰店"
    assert item["storyboard"]["scenes"][-1].get("generated_outro") is True


def test_brand_validation_errors_and_warnings(_dirs):
    (_dirs["assets"] / "logo.png").write_bytes(_png_bytes())
    missing = video_render.validate_storyboard(_brand_storyboard(logo="missing.png"))
    assert missing["ok"] is False
    assert any("品牌 Logo不存在" in err for err in missing["errors"])

    bad_color = video_render.validate_storyboard(_brand_storyboard(brand_color="blue"))
    assert bad_color["ok"] is False
    assert any("brand.brand_color" in err for err in bad_color["errors"])

    bad_brand = video_render.validate_storyboard({**TINY, "name": "坏品牌", "brand": "x", "scenes": [{"duration": 1, "title": "a"}]})
    assert bad_brand["ok"] is False
    assert any("brand 必须是对象" in err for err in bad_brand["errors"])

    too_long = video_render.validate_storyboard(
        _brand_storyboard(watermark_text="水" * 60, disclaimer="免" * 150, outro={"title": "片尾", "duration": 99})
    )
    assert too_long["ok"] is True
    assert len(too_long["storyboard"]["brand"]["watermark_text"]) == video_render.MAX_WATERMARK_CHARS
    assert len(too_long["storyboard"]["brand"]["disclaimer"]) == video_render.MAX_DISCLAIMER_CHARS
    assert too_long["storyboard"]["brand"]["outro"]["duration"] == video_render.MAX_OUTRO_DURATION
    assert any("watermark_text" in msg for msg in too_long["warnings"])
    assert any("outro.duration" in msg for msg in too_long["warnings"])

    # 非法的 Logo 位置回退为左上角并提示
    fallback = video_render.validate_storyboard(_brand_storyboard(logo_position="center"))
    assert fallback["ok"] is True
    assert fallback["storyboard"]["brand"]["logo_position"] == "top-left"
    assert any("logo_position" in msg for msg in fallback["warnings"])

    # 40 镜满额时再加片尾会超上限
    full_scenes = [{"duration": 0.5, "color": "#101828", "title": f"镜{i}"} for i in range(40)]
    overflow = video_render.validate_storyboard(
        {"name": "满镜", **TINY, "brand": {"outro": {"title": "片尾"}}, "scenes": full_scenes}
    )
    assert overflow["ok"] is False
    assert any("添加品牌片尾后超过最多" in err for err in overflow["errors"])


def test_brand_compliance_scan_covers_brand_text():
    hits = video_studio.scan_compliance(
        {
            "name": "品牌合规",
            "brand": {
                "watermark_text": "官方正品",
                "disclaimer": "全网最低价",
                "outro": {
                    "title": "销量第一",
                    "subtitle": "最后一天",
                    "voiceover": "无效退款",
                },
            },
            "scenes": [{"title": "普通标题", "subtitle": "普通字幕"}],
        }
    )
    fields = {(hit["scene"], hit["field"]) for hit in hits}
    assert (None, "disclaimer") in fields
    assert (None, "outro_title") in fields
    assert (None, "outro_subtitle") in fields
    assert (None, "outro_voiceover") in fields
    words = {hit["word"] for hit in hits}
    assert {"全网最低", "销量第一", "最后一天", "无效退款"} <= words


def test_brand_presets_crud(_dirs):
    (_dirs["assets"] / "logo.png").write_bytes(_png_bytes())
    payload = {
        "name": "清透研究所品牌包",
        "logo": "logo.png",
        "logo_position": "top-right",
        "logo_scale": 0.18,
        "logo_opacity": 0.95,
        "watermark_text": "清透研究所",
        "watermark_opacity": 0.3,
        "brand_color": "#0F766E",
        "disclaimer": "效果因人而异",
        "outro": {"title": "关注领券", "subtitle": "点击看详情", "voiceover": "", "duration": 3},
    }
    item = video_brand.save_brand(payload)
    assert item["id"].startswith("br_") and item["brand_color"] == "#0F766E"
    assert item["logo_position"] == "top-right"
    assert len(video_brand.list_brands()) == 1

    updated = video_brand.save_brand({**payload, "id": item["id"], "name": "清透研究所品牌包2", "logo_scale": 0.2})
    assert updated["id"] == item["id"] and updated["name"] == "清透研究所品牌包2"
    assert updated["created_at"] == item["created_at"] and updated["logo_scale"] == 0.2
    assert len(video_brand.list_brands()) == 1

    with pytest.raises(video_brand.BrandError, match="品牌预设名称"):
        video_brand.save_brand({**payload, "name": "  "})
    with pytest.raises(video_brand.BrandError, match="Logo 素材不存在"):
        video_brand.save_brand({**payload, "logo": "nope.png"})
    with pytest.raises(video_brand.BrandError, match="品牌主色"):
        video_brand.save_brand({**payload, "brand_color": "red"})
    with pytest.raises(video_brand.BrandError, match="Logo 宽度占比"):
        video_brand.save_brand({**payload, "logo_scale": 0.9})
    with pytest.raises(video_brand.BrandError, match="片尾时长"):
        video_brand.save_brand({**payload, "outro": {"title": "x", "duration": 0.2}})
    with pytest.raises(video_brand.BrandNotFound):
        video_brand.save_brand({**payload, "id": "br_missing"})

    deleted = video_brand.delete_brand(item["id"])
    assert deleted["ok"] is True and video_brand.list_brands() == []
    with pytest.raises(video_brand.BrandNotFound):
        video_brand.delete_brand(item["id"])


def test_asset_library_stream_limits_and_path_guard(_dirs, monkeypatch):
    saved = video_studio.save_asset_stream("../../产品 图.PNG", io.BytesIO(_png_bytes()))
    assert saved["name"] == "产品_图.png" and saved["kind"] == "image"
    duplicate = video_studio.save_asset_stream("产品 图.PNG", io.BytesIO(_png_bytes()))
    assert duplicate["name"] == "产品_图_2.png"
    audio = video_studio.save_asset_stream("bgm.mp3", io.BytesIO(b"ID3-demo"))
    video = video_studio.save_asset_stream("clip.mp4", io.BytesIO(b"\x00\x00\x00\x18ftypmp42"))

    listing = video_studio.list_assets()
    assert listing["counts"] == {"all": 4, "image": 2, "video": 1, "audio": 1}
    assert {item["name"] for item in listing["items"]} == {
        "产品_图.png",
        "产品_图_2.png",
        "bgm.mp3",
        "clip.mp4",
    }
    images = video_studio.list_assets("image", "产品")
    assert len(images["items"]) == 2 and images["counts"]["all"] == 4
    assert audio["url"].startswith("/video-render/assets/") and video["limit_bytes"] == 120 * 1024 * 1024

    with pytest.raises(VideoRenderError, match="不支持的素材格式"):
        video_studio.save_asset_stream("evil.exe", io.BytesIO(b"MZ"))
    with pytest.raises(VideoRenderError, match="上传文件为空"):
        video_studio.save_asset_stream("empty.png", io.BytesIO(b""))
    monkeypatch.setitem(video_studio.ASSET_LIMITS, "image", 10)
    with pytest.raises(VideoRenderError, match="素材体积超过上限"):
        video_studio.save_asset_stream("big.png", io.BytesIO(_png_bytes()))
    assert not list(_dirs["assets"].glob("*.part"))

    path, media_type = video_studio.resolve_asset_file("产品_图.png")
    assert path.is_file() and media_type == "image/png"
    with pytest.raises(VideoRenderError, match="素材名称不合法"):
        video_studio.resolve_asset_file("../video_render/brands.json")
    with pytest.raises(FileNotFoundError):
        video_studio.resolve_asset_file("missing.png")
    assert video_studio.delete_asset("bgm.mp3") == {"ok": True, "name": "bgm.mp3"}
    assert video_studio.list_assets()["counts"]["all"] == 3


def test_asset_and_brand_http_endpoints(_dirs):
    with TestClient(app) as client:
        status = client.get("/video-render/status")
        assert status.status_code == 200
        assert "storyboard_tones" in status.json()
        assert "高能种草" in status.json()["storyboard_tones"]

        upload = client.post(
            "/video-render/assets",
            files={"file": ("接口 logo.png", _png_bytes(), "image/png")},
        )
        assert upload.status_code == 200, upload.text
        uploaded = upload.json()["item"]
        assert uploaded["name"] == "接口_logo.png" and uploaded["kind"] == "image"

        bad_upload = client.post(
            "/video-render/assets",
            files={"file": ("script.exe", b"MZ", "application/octet-stream")},
        )
        assert bad_upload.status_code == 400

        listing = client.get("/video-render/assets", params={"kind": "image"})
        assert listing.status_code == 200
        assert listing.json()["counts"]["image"] == 1
        assert listing.json()["items"][0]["name"] == "接口_logo.png"

        raw = client.get("/video-render/assets/接口_logo.png")
        assert raw.status_code == 200 and raw.headers["content-type"].startswith("image/png")
        assert raw.content.startswith(b"\x89PNG")

        missing = client.get("/video-render/assets/none.png")
        assert missing.status_code == 404

        save = client.post(
            "/video-render/brands",
            json={
                "name": "接口品牌包",
                "logo": uploaded["name"],
                "logo_position": "bottom-right",
                "logo_scale": 0.14,
                "brand_color": "#1D4ED8",
                "watermark_text": "接口品牌",
                "disclaimer": "以实际使用为准",
                "outro": {"title": "感谢观看", "subtitle": "点击了解", "duration": 2},
            },
        )
        assert save.status_code == 200, save.text
        brand_item = save.json()["item"]
        assert brand_item["id"].startswith("br_") and brand_item["logo"] == "接口_logo.png"

        listed = client.get("/video-render/brands")
        assert listed.status_code == 200
        assert listed.json()["count"] == 1
        assert listed.json()["items"][0]["name"] == "接口品牌包"

        bad_brand = client.post("/video-render/brands", json={"name": "坏品牌", "logo": "missing.png"})
        assert bad_brand.status_code == 400

        deleted_brand = client.delete(f"/video-render/brands/{brand_item['id']}")
        assert deleted_brand.status_code == 200 and deleted_brand.json()["items"] == []
        assert client.delete(f"/video-render/brands/{brand_item['id']}").status_code == 404

        deleted_asset = client.delete("/video-render/assets/接口_logo.png")
        assert deleted_asset.status_code == 200 and deleted_asset.json()["ok"] is True
        assert client.get("/video-render/assets/接口_logo.png").status_code == 404
