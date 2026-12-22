"""视频审片/版本对比/投放回流测试。"""

import datetime as dt
import json
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.core import video_render, video_review
from app.main import app

TINY = {"width": 180, "height": 320, "fps": 15}


@pytest.fixture(autouse=True)
def _review_env(tmp_path, monkeypatch):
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


def _render(storyboard: dict) -> dict:
    manifest = video_render.render_batch([storyboard], max_workers=1)
    item = manifest["items"][0]
    assert item["ok"] is True, item.get("error")
    return manifest


# ---------------------------------------------------------------- 审片分享
def test_review_share_password_feedback_and_revoke():
    manifest = _render(
        _tiny_storyboard(
            "审片测试",
            scenes=[
                {"duration": 0.5, "color": "#101828", "title": "全网最低价", "subtitle": "清爽控油"},
                {"duration": 0.5, "color": "#0F766E", "title": "换季也稳", "subtitle": "一罐搞定"},
            ],
        )
    )
    job_id = manifest["job_id"]
    with pytest.raises(video_review.ReviewError, match="不存在"):
        video_review.create_review_share("vr_missing", owner_id="u1", owner_name="运营")

    share = video_review.create_review_share(
        job_id,
        owner_id="u1",
        owner_name="运营-小林",
        title="夏日新品审片",
        note="重点看前 3 秒",
        expires_days=999,
        password="1234",
    )
    assert share["job_id"] == job_id
    assert share["protected"] is True
    assert share["title"] == "夏日新品审片"
    assert "password_hash" not in share
    assert "output_dir" not in share
    token = share["token"]
    expires = dt.datetime.fromisoformat(share["expires_at"])
    assert 29 <= (expires - dt.datetime.now()).days <= 31

    with pytest.raises(video_review.ReviewPasswordRequired, match="访问密码"):
        video_review.get_public_review(token)
    with pytest.raises(video_review.ReviewPasswordInvalid, match="密码错误"):
        video_review.get_public_review(token, password="0000")
    public = video_review.get_public_review(token, password="1234", ip="1.2.3.4", user_agent="pytest")
    assert public["title"] == "夏日新品审片"
    assert public["views"] == 1
    assert public["job"]["job_id"] == job_id
    item = public["job"]["items"][0]
    assert item["file"].endswith(".mp4")
    assert item["storyboard"]["scenes"][0]["title"] == "全网最低价"
    assert any(hit["word"] == "全网最低" for hit in item["compliance_hits"])
    assert "output_dir" not in json.dumps(public, ensure_ascii=False)
    assert video_review.get_public_review(token, password="1234", touch=False)["views"] == 1

    with pytest.raises(video_review.ReviewError, match="审片人称呼"):
        video_review.add_review_feedback(token, reviewer=" ", decision="approve", password="1234")
    with pytest.raises(video_review.ReviewError, match="仅支持"):
        video_review.add_review_feedback(token, reviewer="客户", decision="maybe", password="1234")
    with pytest.raises(video_review.ReviewError, match="修改意见"):
        video_review.add_review_feedback(token, reviewer="客户", decision="reject", password="1234")
    with pytest.raises(video_review.ReviewError, match="审片意见"):
        video_review.add_review_feedback(token, reviewer="客户", decision="comment", password="1234")
    with pytest.raises(video_review.ReviewPasswordInvalid):
        video_review.add_review_feedback(
            token, reviewer="客户", decision="approve", password="bad"
        )
    first = video_review.add_review_feedback(
        token, reviewer="客户-王总", decision="approve", password="1234"
    )
    assert first["feedback"][0]["decision_label"] == "通过"
    second = video_review.add_review_feedback(
        token, reviewer="运营-阿泽", decision="reject", comment="结尾卖点再突出", password="1234"
    )
    assert len(second["feedback"]) == 2
    assert second["feedback"][0]["decision"] == "reject"
    assert second["feedback"][1]["reviewer"] == "客户-王总"

    listed = video_review.list_review_shares(job_id=job_id)
    assert len(listed) == 1 and listed[0]["feedback_count"] == 2
    assert listed[0]["latest_feedback"]["reviewer"] == "运营-阿泽"
    assert listed[0]["views"] == 1
    assert len(listed[0]["access_log"]) == 1 and listed[0]["access_log"][0]["ip"] == "1.2.3.4"

    with pytest.raises(video_review.ReviewError, match="无权"):
        video_review.revoke_review_share(token, owner_id="u2")
    assert video_review.revoke_review_share(token, owner_id="u1") is True
    with pytest.raises(video_review.ReviewError, match="已被撤销"):
        video_review.get_public_review(token, password="1234")
    with pytest.raises(video_review.ReviewError, match="已被撤销"):
        video_review.review_video_path(token, item["file"], password="1234")
    assert video_review.revoke_review_share("not-exist", owner_id="u1") is False


def test_review_share_expiry_video_access_and_cleanup(_review_env):
    manifest = _render(_tiny_storyboard("视频访问"))
    job_id = manifest["job_id"]
    file_name = manifest["items"][0]["file"]
    share = video_review.create_review_share(job_id, owner_id="u1", owner_name="运营", expires_days=-3)
    token = share["token"]
    assert share["protected"] is False
    expires = dt.datetime.fromisoformat(share["expires_at"])
    assert 0 <= (expires - dt.datetime.now()).total_seconds() <= 86400

    path = video_review.review_video_path(token, file_name)
    assert path is not None and path.is_file()
    assert video_review.review_video_path(token, "other.mp4") is None
    assert video_review.review_video_path(token, "../manifest.json") is None
    with pytest.raises(video_review.ReviewError, match="不存在"):
        video_review.review_video_path("missing-token", file_name)

    review_file = _review_env["root"] / "video_reviews.json"
    data = json.loads(review_file.read_text(encoding="utf-8"))
    data["items"][0]["expires_at"] = (dt.datetime.now() - dt.timedelta(hours=1)).isoformat()
    review_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(video_review.ReviewError, match="已过期"):
        video_review.get_public_review(token)
    with pytest.raises(video_review.ReviewError, match="已过期"):
        video_review.review_video_path(token, file_name)

    now = dt.datetime.now()
    records = [
        {"token": "old-expired", "expires_at": (now - dt.timedelta(days=10)).isoformat()},
        {"token": "fresh-expired", "expires_at": (now - dt.timedelta(days=2)).isoformat()},
        {
            "token": "old-revoked",
            "expires_at": (now + dt.timedelta(days=5)).isoformat(),
            "revoked": True,
            "revoked_at": (now - dt.timedelta(days=9)).isoformat(),
        },
    ]
    kept, removed = video_review._cleanup_reviews(records, now=now)
    assert removed == 2
    assert [item["token"] for item in kept] == ["fresh-expired"]


# ---------------------------------------------------------------- 版本对比
def test_compare_jobs_detects_changes_and_performance():
    base = _render(_tiny_storyboard("版本A"))
    target = _render(
        _tiny_storyboard(
            "版本B",
            scenes=[
                {"duration": 0.5, "color": "#101828", "title": "清爽控油 2.0", "subtitle": "12 小时不拔干"},
                {"duration": 0.5, "color": "#0F766E", "title": "换季也稳", "subtitle": "一罐搞定"},
                {"duration": 0.5, "color": "#1D4ED8", "title": "现在下单", "subtitle": "点左下角"},
            ],
        )
    )
    base_id, target_id = base["job_id"], target["job_id"]
    result = video_review.compare_jobs(base_id, target_id)
    assert result["same"] is False
    assert result["summary"]["change_count"] >= 4
    assert result["summary"]["scene_change_count"] >= 2
    assert result["base"]["job_id"] == base_id and result["target"]["job_id"] == target_id
    item = result["items"][0]
    changes = {(change["scope"], change.get("scene"), change["field"]): change for change in item["changes"]}
    assert changes[("scene", 1, "title")]["before"] == "清爽控油"
    assert changes[("scene", 1, "title")]["after"] == "清爽控油 2.0"
    assert changes[("scene", 3, "exists")]["after"] == "存在"
    assert any(change["field"] == "total_duration" for change in item["changes"])
    assert item["performance"] is None

    base_perf = video_review.upsert_performance(
        {
            "job_id": base_id,
            "impressions": 1000,
            "clicks": 100,
            "conversions": 10,
            "spend": 100,
            "revenue": 200,
            "platform": "douyin",
        },
        updated_by="运营",
    )
    target_perf = video_review.upsert_performance(
        {
            "job_id": target_id,
            "impressions": 2000,
            "clicks": 300,
            "conversions": 30,
            "spend": 150,
            "revenue": 450,
            "platform": "qianchuan",
        },
        updated_by="运营",
    )
    assert base_perf["metrics"]["roi"] == 2.0
    assert target_perf["metrics"]["roi"] == 3.0

    with_perf = video_review.compare_jobs(base_id, target_id)
    perf_cmp = with_perf["items"][0]["performance"]
    assert perf_cmp is not None
    assert perf_cmp["base"]["metrics"]["roi"] == 2.0
    assert perf_cmp["target"]["metrics"]["roi"] == 3.0
    assert perf_cmp["delta"]["roi"] == 1.0
    assert perf_cmp["delta"]["ctr"] == pytest.approx(0.05)
    assert perf_cmp["delta"]["cpa"] == pytest.approx(-5.0)

    same = video_review.compare_jobs(base_id, base_id)
    assert same["same"] is True
    assert same["summary"]["change_count"] == 0
    with pytest.raises(video_review.ReviewError, match="对比版本不存在"):
        video_review.compare_jobs(base_id, "vr_nope")
    with pytest.raises(video_review.ReviewError, match="基准版本不存在"):
        video_review.compare_jobs("vr_nope", target_id)


def test_compare_missing_item_and_storyboard_globals():
    base = _render(_tiny_storyboard("单条"))
    target_manifest = _render(
        _tiny_storyboard(
            "变体",
            tts={"voice": "Microsoft Huihui Desktop", "rate": 2},
            scenes=[
                {"duration": 0.5, "color": "#101828", "title": "清爽控油", "subtitle": "12 小时不拔干"},
                {"duration": 0.5, "color": "#0F766E", "title": "换季也稳", "subtitle": "一罐搞定", "voiceover": "最后一天别错过"},
            ],
        )
    )
    result = video_review.compare_jobs(base["job_id"], target_manifest["job_id"])
    labels = {(change["scope"], change["field"]): change for change in result["items"][0]["changes"]}
    assert ("storyboard", "has_voiceover") in labels
    assert ("storyboard", "tts.voice") in labels
    assert ("storyboard", "tts.rate") in labels
    assert any(
        change["scope"] == "scene" and change["field"] == "voiceover" and change["after"] == "最后一天别错过"
        for change in result["items"][0]["changes"]
    )


# ---------------------------------------------------------------- 投放回流
def test_performance_upsert_validation_list_delete():
    manifest = _render(_tiny_storyboard("投放测试"))
    job_id = manifest["job_id"]
    file_name = manifest["items"][0]["file"]

    with pytest.raises(video_review.ReviewError, match="不存在"):
        video_review.upsert_performance({"job_id": "vr_missing", "impressions": 1})
    with pytest.raises(video_review.ReviewError, match="不属于该渲染任务"):
        video_review.upsert_performance({"job_id": job_id, "file": "other.mp4", "impressions": 1})
    with pytest.raises(video_review.ReviewError, match="点击次数不能大于曝光次数"):
        video_review.upsert_performance({"job_id": job_id, "impressions": 10, "clicks": 11})
    with pytest.raises(video_review.ReviewError, match="转化数不能大于点击次数"):
        video_review.upsert_performance({"job_id": job_id, "impressions": 10, "clicks": 5, "conversions": 6})
    with pytest.raises(video_review.ReviewError, match="不能为负数"):
        video_review.upsert_performance({"job_id": job_id, "impressions": 10, "spend": -1})
    with pytest.raises(video_review.ReviewError, match="必须是数字"):
        video_review.upsert_performance({"job_id": job_id, "impressions": "abc"})
    with pytest.raises(video_review.ReviewError, match="必须是整数"):
        video_review.upsert_performance({"job_id": job_id, "impressions": 1.5})

    created = video_review.upsert_performance(
        {
            "job_id": job_id,
            "file": file_name,
            "platform": "qianchuan",
            "date_start": "2026-12-01",
            "date_end": "2026-12-07",
            "note": "测试计划",
            "impressions": 10000,
            "clicks": 500,
            "conversions": 25,
            "spend": 1000,
            "revenue": 4000,
        },
        updated_by="运营-小林",
    )
    assert created["id"].startswith("pf_")
    assert created["name"]
    assert created["metrics"] == {
        "impressions": 10000,
        "clicks": 500,
        "conversions": 25,
        "spend": 1000.0,
        "revenue": 4000.0,
        "ctr": 0.05,
        "cvr": 0.05,
        "cpc": 2.0,
        "cpa": 40.0,
        "roi": 4.0,
        "cpm": 100.0,
    }
    updated = video_review.upsert_performance(
        {
            "job_id": job_id,
            "file": file_name,
            "impressions": 10000,
            "clicks": 500,
            "conversions": 25,
            "spend": 800,
            "revenue": 4800,
        },
        updated_by="运营-阿泽",
    )
    assert updated["id"] == created["id"]
    assert updated["metrics"]["roi"] == 6.0
    assert updated["metrics"]["cpa"] == 32.0
    assert updated["created_at"] == created["created_at"]
    assert updated["note"] == ""

    listing = video_review.list_performance(job_id=job_id)
    assert len(listing["items"]) == 1
    assert listing["summary"]["count"] == 1
    assert listing["summary"]["spend"] == 800.0
    assert listing["summary"]["roi"] == 6.0
    empty = video_review.list_performance(job_id="vr_missing")
    assert empty["items"] == [] and empty["summary"]["count"] == 0
    assert video_review.list_performance()["summary"]["count"] == 1

    assert video_review.delete_performance("pf_missing") is False
    assert video_review.delete_performance(created["id"]) is True
    assert video_review.list_performance()["items"] == []


# ---------------------------------------------------------------- HTTP 全链路
def test_http_review_compare_performance_flow():
    base = _render(_tiny_storyboard("接口基准"))
    target = _render(
        _tiny_storyboard(
            "接口新版",
            scenes=[
                {"duration": 0.5, "color": "#101828", "title": "新标题", "subtitle": "12 小时不拔干"},
                {"duration": 0.5, "color": "#0F766E", "title": "换季也稳", "subtitle": "一罐搞定"},
            ],
        )
    )
    base_id, target_id = base["job_id"], target["job_id"]
    file_name = base["items"][0]["file"]

    with TestClient(app) as client:
        created = client.post(
            f"/video-render/jobs/{base_id}/review-share",
            json={"title": "接口审片", "note": "请审", "expires_days": 3, "password": "pw"},
        )
        assert created.status_code == 200, created.text
        share = created.json()["share"]
        token = share["token"]
        assert share["protected"] is True and share["title"] == "接口审片"

        listed = client.get("/video-render/reviews", params={"job_id": base_id})
        assert listed.status_code == 200
        assert listed.json()["items"][0]["token"] == token

        gate = client.get(f"/review/{token}")
        assert gate.status_code == 401 and "访问密码" in gate.json()["detail"]
        wrong = client.get(f"/review/{token}", headers={"X-Review-Password": "bad"})
        assert wrong.status_code == 403 and "密码" in wrong.json()["detail"]
        public = client.get(f"/review/{token}", headers={"X-Review-Password": "pw"})
        assert public.status_code == 200, public.text
        assert "no-store" in public.headers["cache-control"]
        assert "noindex" in public.headers["x-robots-tag"]
        body = public.json()
        assert body["title"] == "接口审片"
        assert body["job"]["job_id"] == base_id
        assert body["views"] == 1
        assert "password_hash" not in public.text

        video_no_pwd = client.get(f"/review/{token}/videos/{quote(file_name)}")
        assert video_no_pwd.status_code == 401
        video_bad = client.get(f"/review/{token}/videos/{quote(file_name)}", params={"pwd": "bad"})
        assert video_bad.status_code == 403
        video_ok = client.get(f"/review/{token}/videos/{quote(file_name)}", params={"pwd": "pw"})
        assert video_ok.status_code == 200
        assert video_ok.headers["content-type"].startswith("video/mp4")
        assert len(video_ok.content) > 100
        assert client.get(f"/review/{token}/videos/other.mp4", params={"pwd": "pw"}).status_code == 404

        feedback = client.post(
            f"/review/{token}/feedback",
            json={"reviewer": "客户-王总", "decision": "reject", "comment": "第 1 镜标题再短一点"},
            headers={"X-Review-Password": "pw"},
        )
        assert feedback.status_code == 200, feedback.text
        assert feedback.json()["feedback"][0]["decision_label"] == "需修改"
        bad_feedback = client.post(
            f"/review/{token}/feedback",
            json={"reviewer": "客户", "decision": "reject", "comment": ""},
            headers={"X-Review-Password": "pw"},
        )
        assert bad_feedback.status_code == 400

        compare = client.get(f"/video-render/jobs/{base_id}/compare/{target_id}")
        assert compare.status_code == 200, compare.text
        cmp_body = compare.json()
        assert cmp_body["same"] is False
        assert any(
            change["field"] == "title" and change["before"] == "清爽控油" and change["after"] == "新标题"
            for change in cmp_body["items"][0]["changes"]
        )
        assert client.get(f"/video-render/jobs/{base_id}/compare/vr_nope").status_code == 404

        perf = client.post(
            "/video-render/performance",
            json={
                "job_id": base_id,
                "file": file_name,
                "platform": "douyin",
                "impressions": 1000,
                "clicks": 100,
                "conversions": 10,
                "spend": 100,
                "revenue": 250,
            },
        )
        assert perf.status_code == 200, perf.text
        perf_item = perf.json()["item"]
        assert perf_item["metrics"]["roi"] == 2.5
        bad_perf = client.post(
            "/video-render/performance",
            json={"job_id": base_id, "impressions": 1, "clicks": 5},
        )
        assert bad_perf.status_code == 400
        perf_list = client.get("/video-render/performance", params={"job_id": base_id})
        assert perf_list.status_code == 200
        assert perf_list.json()["summary"]["revenue"] == 250.0
        assert client.delete(f"/video-render/performance/{perf_item['id']}").status_code == 200
        assert client.delete(f"/video-render/performance/{perf_item['id']}").status_code == 404

        revoked = client.delete(f"/video-render/reviews/{token}")
        assert revoked.status_code == 200
        assert client.get(f"/review/{token}", headers={"X-Review-Password": "pw"}).status_code == 404
        assert client.delete("/video-render/reviews/missing").status_code == 404
