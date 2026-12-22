"""视频交付包（ZIP / SRT / 源分镜）与投放复盘洞察测试。"""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core import video_delivery, video_render, video_review
from app.main import app

TINY = {"width": 180, "height": 320, "fps": 15}


@pytest.fixture(autouse=True)
def _delivery_env(tmp_path, monkeypatch):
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
    monkeypatch.setattr(video_review, "REVIEW_FILE", root / "video_reviews.json")
    monkeypatch.setattr(video_review, "PERFORMANCE_FILE", root / "performance.json")
    monkeypatch.setattr(video_render, "_TTS_STATUS_CACHE", None)
    for env in ("VIDEO_TTS_API_BASE", "VIDEO_TTS_API_KEY", "VIDEO_TTS_MODEL", "VIDEO_TTS_VOICE"):
        monkeypatch.delenv(env, raising=False)
    return {"root": root, "output": output}


def _storyboard(name: str = "交付测试", **extra):
    storyboard = {
        "name": name,
        **TINY,
        "scenes": [
            {
                "duration": 0.5,
                "color": "#101828",
                "title": "全网最低价",
                "subtitle": "12 小时不拔干",
            },
            {
                "duration": 0.5,
                "color": "#0F766E",
                "title": "换季也稳",
                "subtitle": "一罐搞定",
            },
        ],
    }
    storyboard.update(extra)
    return storyboard


def _render(storyboard: dict) -> dict:
    manifest = video_render.render_batch([storyboard], max_workers=1)
    item = manifest["items"][0]
    assert item["ok"] is True, item.get("error")
    return manifest


def test_storyboard_to_srt_and_editable_storyboard():
    srt = video_delivery.storyboard_to_srt(_storyboard())
    assert "1\n00:00:00,000 --> 00:00:00,500\n12 小时不拔干" in srt
    assert "2\n00:00:00,500 --> 00:00:01,000\n一罐搞定" in srt
    # 无 subtitle 时回退 title，全空则跳过但时间轴继续累计
    fallback = video_delivery.storyboard_to_srt(
        {
            "scenes": [
                {"duration": 1, "title": "只有标题", "subtitle": ""},
                {"duration": 1, "title": "", "subtitle": ""},
                {"duration": 2, "title": "第三镜", "subtitle": ""},
            ]
        }
    )
    assert "00:00:00,000 --> 00:00:01,000\n只有标题" in fallback
    assert "00:00:02,000 --> 00:00:04,000\n第三镜" in fallback
    assert video_delivery.storyboard_to_srt(None) == ""
    assert video_delivery.storyboard_to_srt({"scenes": [{"duration": 0, "title": "x"}]}) == ""

    manifest = _render(_storyboard("可编辑分镜"))
    job_id = manifest["job_id"]
    detail = video_delivery.editable_storyboard(job_id)
    assert detail["from_sidecar"] is True
    assert detail["file"] == manifest["items"][0]["file"]
    source = detail["storyboard"]
    assert source["scenes"][0]["color"] == "#101828"
    assert source["scenes"][1]["subtitle"] == "一罐搞定"
    checked_source = video_render.validate_storyboard(source)
    assert checked_source["ok"] is True, checked_source.get("errors")
    assert video_delivery.editable_storyboard(job_id, detail["file"])["name"] == "可编辑分镜"
    with pytest.raises(video_delivery.DeliveryError, match="不存在"):
        video_delivery.editable_storyboard("vr_missing")
    with pytest.raises(video_delivery.DeliveryError, match="不属于"):
        video_delivery.editable_storyboard(job_id, "other.mp4")


def test_fallback_source_storyboard_for_legacy_job(_delivery_env):
    manifest = _render(_storyboard("旧任务降级"))
    job_id = manifest["job_id"]
    folder = _delivery_env["output"] / job_id
    for sidecar in folder.glob("*.render.json"):
        sidecar.unlink()
    detail = video_delivery.editable_storyboard(job_id)
    assert detail["from_sidecar"] is False
    source = detail["storyboard"]
    assert source["name"] == "旧任务降级"
    assert source["scenes"][0]["color"] == "#101828"
    assert source["scenes"][0]["title"] == "全网最低价"
    assert source["scenes"][0]["subtitle"] == "12 小时不拔干"
    assert source["scenes"][1]["duration"] == 0.5
    checked = video_render.validate_storyboard(source)
    assert checked["ok"] is True, checked.get("errors")


def test_build_delivery_package_contents(_delivery_env):
    manifest = _render(_storyboard("交付完整版"))
    job_id = manifest["job_id"]
    file_name = manifest["items"][0]["file"]
    video_path = video_render.job_video_path(job_id, file_name)
    assert video_path is not None

    share = video_review.create_review_share(
        job_id, owner_id="u1", owner_name="运营", title="客户审片", expires_days=3
    )
    video_review.add_review_feedback(
        share["token"], reviewer="客户-王总", decision="reject", comment="开头再亮一点"
    )
    created = video_review.upsert_performance(
        {
            "job_id": job_id,
            "file": file_name,
            "platform": "douyin",
            "impressions": 1000,
            "clicks": 100,
            "conversions": 10,
            "spend": 100,
            "revenue": 250,
            "note": "首轮测试",
        },
        updated_by="运营",
    )

    package = video_delivery.build_delivery_package(job_id)
    try:
        assert package["path"].is_file()
        assert package["filename"] == f"交付完整版_交付包_{job_id}.zip"
        assert package["summary"] == {
            "job_id": job_id,
            "videos": 1,
            "storyboards": 1,
            "subtitles": 1,
            "performance": 1,
            "reviews": 1,
            "feedback": 1,
        }
        with zipfile.ZipFile(package["path"]) as zf:
            names = zf.namelist()
            assert "清单.md" in names
            assert "manifest.json" in names
            assert "投放数据.csv" in names
            assert "审片意见.md" in names
            video_entries = [name for name in names if name.startswith("成片/") and name.endswith(".mp4")]
            story_entries = [name for name in names if name.startswith("分镜/") and name.endswith(".json")]
            srt_entries = [name for name in names if name.startswith("字幕/") and name.endswith(".srt")]
            assert len(video_entries) == 1
            assert len(story_entries) == 1
            assert len(srt_entries) == 1
            assert zf.read(video_entries[0]) == video_path.read_bytes()

            source = json.loads(zf.read(story_entries[0]).decode("utf-8"))
            assert source["scenes"][0]["color"] == "#101828"
            assert source["scenes"][1]["title"] == "换季也稳"
            srt_text = zf.read(srt_entries[0]).decode("utf-8")
            assert "12 小时不拔干" in srt_text and "一罐搞定" in srt_text

            report = zf.read("清单.md").decode("utf-8")
            assert "交付完整版" in report
            assert "通过 1 / 共 1 条" in report
            assert "广告法高风险词：全网最低" in report
            assert "分镜文件：" in report and "字幕文件：" in report
            assert "镜头文案" in report and "12 小时不拔干" in report

            cleaned_manifest = zf.read("manifest.json").decode("utf-8")
            assert "output_dir" not in cleaned_manifest
            assert str(_delivery_env["root"]) not in report

            csv_text = zf.read("投放数据.csv").decode("utf-8-sig")
            assert "渲染任务" in csv_text and "ROI" in csv_text
            assert "2.5000" in csv_text and "首轮测试" in csv_text
            assert "100.00" in csv_text

            review_md = zf.read("审片意见.md").decode("utf-8")
            assert "客户审片" in review_md
            assert "客户-王总" in review_md and "需修改" in review_md and "开头再亮一点" in review_md
    finally:
        package["path"].unlink(missing_ok=True)
    assert not list(package["path"].parent.glob(".delivery_*.zip"))
    assert created["id"]

    with pytest.raises(video_delivery.DeliveryError, match="不存在"):
        video_delivery.build_delivery_package("vr_missing")


def test_performance_insights_rank_group_and_suggestions():
    empty = video_review.performance_insights()
    assert empty["summary"]["count"] == 0
    assert empty["ranking"] == []
    assert any(item["title"] == "还没有投放数据" for item in empty["suggestions"])

    good = _render(_storyboard("高 ROI 版本"))
    poor_storyboard = _storyboard("低效版本")
    poor_storyboard.update({"width": 180, "height": 180})
    poor = _render(poor_storyboard)
    good_file = good["items"][0]["file"]
    poor_file = poor["items"][0]["file"]
    video_review.upsert_performance(
        {
            "job_id": good["job_id"],
            "file": good_file,
            "platform": "douyin",
            "impressions": 1000,
            "clicks": 100,
            "conversions": 10,
            "spend": 100,
            "revenue": 250,
        }
    )
    video_review.upsert_performance(
        {
            "job_id": poor["job_id"],
            "file": poor_file,
            "platform": "kuaishou",
            "impressions": 10000,
            "clicks": 50,
            "conversions": 0,
            "spend": 100,
            "revenue": 50,
        }
    )

    result = video_review.performance_insights()
    assert result["summary"]["count"] == 2
    assert result["summary"]["spend"] == 200.0
    assert result["summary"]["revenue"] == 300.0
    assert result["summary"]["roi"] == 1.5
    ranking = result["ranking"]
    assert [item["rank"] for item in ranking] == [1, 2]
    assert ranking[0]["name"] == "高 ROI 版本"
    assert ranking[0]["aspect"] == "9:16"
    assert ranking[0]["platform_label"] == "抖音 / 巨量引擎"
    assert ranking[1]["name"] == "低效版本"
    assert ranking[1]["aspect"] == "1:1"
    assert result["top"][0]["name"] == "高 ROI 版本"
    assert result["bottom"][0]["name"] == "低效版本"
    assert {row["key"] for row in result["platforms"]} == {"douyin", "kuaishou"}
    assert {row["key"] for row in result["aspects"]} == {"9:16", "1:1"}
    assert result["platforms"][0]["key"] == "douyin"
    assert result["aspects"][0]["key"] == "9:16"

    titles = " ".join(item["title"] for item in result["suggestions"])
    assert "最佳成片" in titles and "高 ROI 版本" in titles
    assert "待优化成片" in titles and "低效版本" in titles
    assert "点击率偏低" in titles and "0.50%" in titles
    assert "转化率偏低" in titles and "0.00%" in titles
    assert "整体投放健康" in titles
    assert "画幅建议" in titles and "9:16" in titles
    assert "平台建议" in titles and "抖音" in titles
    levels = {item["level"] for item in result["suggestions"]}
    assert {"good", "warn", "info"}.issubset(levels)


def test_http_delivery_storyboard_and_insights_flow(_delivery_env):
    manifest = _render(_storyboard("接口交付"))
    job_id = manifest["job_id"]
    file_name = manifest["items"][0]["file"]
    with TestClient(app) as client:
        pkg = client.get(f"/video-render/jobs/{job_id}/package")
        assert pkg.status_code == 200, pkg.text
        assert pkg.headers["content-type"] == "application/zip"
        assert "attachment" in pkg.headers.get("content-disposition", "")
        assert "no-store" in pkg.headers.get("cache-control", "")
        with zipfile.ZipFile(io.BytesIO(pkg.content)) as zf:
            assert "清单.md" in zf.namelist()
            assert any(name.startswith("成片/") for name in zf.namelist())
        assert pkg.content[:2] == b"PK"
        # 临时 ZIP 在响应结束后被清理
        job_dir = _delivery_env["output"] / job_id
        assert not list(job_dir.glob(".delivery_*.zip"))
        assert client.get("/video-render/jobs/vr_missing/package").status_code == 404

        story = client.get(f"/video-render/jobs/{job_id}/storyboard", params={"file": file_name})
        assert story.status_code == 200, story.text
        body = story.json()
        assert body["job_id"] == job_id and body["file"] == file_name
        assert body["from_sidecar"] is True
        assert body["storyboard"]["scenes"][0]["color"] == "#101828"
        bad_file = client.get(f"/video-render/jobs/{job_id}/storyboard", params={"file": "x.mp4"})
        assert bad_file.status_code == 400
        missing = client.get("/video-render/jobs/vr_missing/storyboard")
        assert missing.status_code == 404

        insights = client.get("/video-render/performance/insights")
        assert insights.status_code == 200, insights.text
        assert insights.json()["summary"]["count"] == 0
        assert insights.json()["suggestions"][0]["title"] == "还没有投放数据"

        saved = client.post(
            "/video-render/performance",
            json={
                "job_id": job_id,
                "file": file_name,
                "platform": "douyin",
                "impressions": 1000,
                "clicks": 100,
                "conversions": 10,
                "spend": 100,
                "revenue": 250,
            },
        )
        assert saved.status_code == 200, saved.text
        insights = client.get("/video-render/performance/insights")
        assert insights.status_code == 200
        payload = insights.json()
        assert payload["summary"]["count"] == 1
        assert payload["ranking"][0]["job_id"] == job_id
        assert payload["ranking"][0]["aspect"] == "9:16"
        assert any("整体投放健康" in item["title"] for item in payload["suggestions"])
