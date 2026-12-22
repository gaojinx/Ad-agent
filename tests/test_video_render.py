"""视频渲染技能测试：分镜校验、渲染、成片校验、批量 manifest、HTTP 接口与对话路由。"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.core import nodes, video_render
from app.main import app
from app.skills import list_skills, select_skill

TINY = {"width": 180, "height": 320, "fps": 15}


@pytest.fixture(autouse=True)
def _render_dirs(tmp_path, monkeypatch):
    """所有渲染产物写到临时目录，不碰项目 config/video_render/output。"""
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
    return {"root": root, "storyboards": storyboards, "assets": assets, "output": output}


def _tiny_storyboard(name: str = "测试_投流A", **extra):
    storyboard = {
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
    storyboard.update(extra)
    return storyboard


def _ffmpeg(*args: str) -> None:
    subprocess.run(
        [video_render._ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error", *args],
        check=True,
    )


# ---------------------------------------------------------------- 技能注册与路由
def test_video_render_skill_registered_and_routed():
    names = {item["name"] for item in list_skills()}
    assert "video_render" in names
    skill = select_skill("用视频渲染技能把这个分镜渲染成投流视频")
    assert skill is not None and skill.name == "video_render"
    assert select_skill("帮我渲染这个分镜").name == "video_render"
    assert select_skill("批量生成投流视频").name == "video_render"
    # 原有取数问题不受影响
    assert select_skill("上周各计划的消耗和线索成本") is None
    assert select_skill("生成昨日投放日报").name == "daily_report"


def test_intent_node_marks_video_render_without_llm(monkeypatch):
    state = {"question": "批量生成投流视频", "original_question": "批量生成投流视频"}
    result = nodes.intent_node(state)
    assert result.get("video_render") is True
    assert result.get("skill_name") == "video_render"
    assert result.get("intent") == "in_scope"
    # 仅取数问句不命中视频渲染
    assert (
        nodes._video_render_requested(
            {"question": "上周各计划的消耗和线索成本", "original_question": "上周各计划的消耗和线索成本"},
            "上周各计划的消耗和线索成本",
            "上周各计划的消耗和线索成本",
        )
        is False
    )


# ---------------------------------------------------------------- 分镜校验
def test_storyboard_validation_normalizes_defaults():
    checked = video_render.validate_storyboard(
        {"name": "默认值", "scenes": [{"duration": 2, "color": "#fff", "text": "标题"}]}
    )
    assert checked["ok"] is True
    spec = checked["storyboard"]
    assert spec["width"] == 1080 and spec["height"] == 1920 and spec["fps"] == 30
    assert spec["total_duration"] == 2.0
    assert spec["scenes"][0]["title"] == "标题"


@pytest.mark.parametrize(
    ("storyboard", "expected_error"),
    [
        ({}, "scenes 必须是非空数组"),
        ({"width": 1081, "scenes": [{"duration": 1, "color": "#000"}]}, "width 必须是偶数"),
        ({"fps": 120, "scenes": [{"duration": 1, "color": "#000"}]}, "fps 必须在 15~60"),
        ({"scenes": [{"color": "#000"}]}, "duration 必填"),
        ({"scenes": [{"duration": 0.1, "color": "#000"}]}, "duration 必须在 0.4~30"),
        ({"scenes": [{"duration": 1}]}, "必须提供 image / video / color"),
        (
            {"scenes": [{"duration": 1, "color": "#000", "image": "x.png"}]},
            "只能提供一个",
        ),
        ({"scenes": [{"duration": 1, "color": "red"}]}, "color 需为 #RRGGBB"),
        ({"scenes": [{"duration": 1, "image": "missing.png"}]}, "背景图片不存在"),
        ({"scenes": [{"duration": 1, "audio": "missing.mp3"}]}, "背景"),
    ],
)
def test_storyboard_validation_reports_errors(storyboard, expected_error):
    checked = video_render.validate_storyboard(storyboard)
    assert checked["ok"] is False
    assert any(expected_error in item for item in checked["errors"]), checked["errors"]


def test_storyboard_rejects_asset_outside_allowed_roots(tmp_path):
    outside = tmp_path / "outside.png"
    Image.new("RGB", (60, 60), (10, 20, 30)).save(outside)
    storyboard = {
        "width": 180,
        "height": 320,
        "scenes": [{"duration": 0.5, "image": "../../outside.png"}],
    }
    checked = video_render.validate_storyboard(storyboard)
    assert checked["ok"] is False
    assert any("超出允许目录" in item for item in checked["errors"])
    # 绝对路径指向允许目录外同样拒绝
    checked_abs = video_render.validate_storyboard(
        {"scenes": [{"duration": 0.5, "image": str(outside)}]}
    )
    assert checked_abs["ok"] is False
    assert any("超出允许目录" in item for item in checked_abs["errors"])


# ---------------------------------------------------------------- 渲染与校验
def test_render_color_scenes_and_validate():
    out_dir = video_render.OUTPUT_DIR
    manifest = video_render.render_batch([_tiny_storyboard()], output_dir=out_dir, max_workers=1)
    assert manifest["summary"]["total"] == 1
    assert manifest["summary"]["ok"] == 1
    item = manifest["items"][0]
    assert item["ok"] is True and item["rendered"] is True and item["schema_ok"] is True
    assert item["validation"]["ok"] is True
    assert item["validation"]["errors"] == []
    check_names = {check["name"] for check in item["validation"]["checks"]}
    assert {"文件存在", "格式探针", "分辨率", "帧率", "时长", "视频编码", "音轨", "完整解码", "画面内容"} <= check_names
    probe = item["validation"]["probe"]
    assert (probe["width"], probe["height"]) == (180, 320)
    assert probe["video_codec"] == "h264" and probe["pix_fmt"] == "yuv420p"
    assert abs(probe["fps"] - 15) <= 0.5
    assert probe["has_audio"] is True and probe["audio_codec"] == "aac"
    job_dir = out_dir / manifest["job_id"]
    assert (job_dir / "manifest.json").is_file()
    assert (job_dir / f"{Path(item['file']).stem}.render.json").is_file()
    assert not (job_dir / "_work").exists()
    report = video_render.build_report(manifest)
    assert "视频渲染完成：成功 1 条，失败 0 条" in report


def test_render_image_video_audio_and_bgm():
    assets = video_render.ASSET_DIR
    img = Image.new("RGB", (400, 600), (30, 80, 160))
    ImageDraw.Draw(img).ellipse([100, 150, 300, 350], fill=(250, 220, 60))
    img.save(assets / "cover.png")
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=0.9", str(assets / "vo.wav"))
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:duration=1.6", str(assets / "bgm.mp3"))
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15:duration=1.5",
        "-pix_fmt", "yuv420p", str(assets / "clip.mp4"),
    )
    storyboard = {
        "name": "混合素材",
        **TINY,
        "bgm": {"path": "bgm.mp3", "volume": 0.2},
        "scenes": [
            {"duration": 0.6, "image": "cover.png", "title": "图片场景", "subtitle": "带口播", "audio": "vo.wav"},
            {"duration": 0.6, "video": "clip.mp4", "title": "视频场景", "subtitle": "覆盖字幕"},
        ],
    }
    manifest = video_render.render_batch([storyboard], max_workers=1)
    item = manifest["items"][0]
    assert item["ok"] is True, item.get("error")
    checks = {check["name"]: check for check in item["validation"]["checks"]}
    assert checks["音量"]["ok"] is True
    assert item["render"]["expect_audio_signal"] is True
    assert item["validation"]["probe"]["duration"] == pytest.approx(1.2, abs=0.35)


def test_validate_video_detects_broken_black_and_silent(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    bad_result = video_render.validate_video(broken)
    assert bad_result["ok"] is False and bad_result["errors"]

    black = tmp_path / "black.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "color=c=black:s=180x320:d=1:r=15",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(black),
    )
    black_result = video_render.validate_video(
        black,
        {"width": 180, "height": 320, "fps": 15, "duration": 1.0, "has_audio": True},
    )
    assert black_result["ok"] is False
    assert any("疑似黑屏" in item for item in black_result["errors"])

    # 静音音轨成片：配置了音频时音量校验必须报错
    manifest = video_render.render_batch([_tiny_storyboard("静音成片")], max_workers=1)
    silent_video = video_render.OUTPUT_DIR / manifest["job_id"] / manifest["items"][0]["file"]
    silent_result = video_render.validate_video(
        silent_video,
        {"has_audio": True, "expect_audio_signal": True},
    )
    assert silent_result["ok"] is False
    assert any("音量" in item or "dB" in item for item in silent_result["errors"])


def test_batch_mixed_success_failure_and_job_queries():
    valid = _tiny_storyboard("成功分镜")
    invalid = {"name": "缺素材", **TINY, "scenes": [{"duration": 0.5, "image": "nope.png"}]}
    manifest = video_render.render_batch(
        [
            valid,
            invalid,
            {"label": "坏 JSON", "error": "JSON 解析失败：Expecting value"},
        ],
        max_workers=2,
    )
    summary = manifest["summary"]
    assert summary["total"] == 3 and summary["ok"] == 1 and summary["failed"] == 2
    items = {item["name"]: item for item in manifest["items"]}
    assert items["成功分镜"]["ok"] is True
    assert items["缺素材"]["schema_ok"] is False and "分镜校验失败" in items["缺素材"]["error"]
    assert "JSON 解析失败" in items["坏 JSON"]["error"]

    job_id = manifest["job_id"]
    loaded = video_render.get_job(job_id)
    assert loaded is not None and loaded["summary"]["total"] == 3
    jobs = video_render.list_jobs()
    assert jobs and jobs[0]["job_id"] == job_id
    video_name = items["成功分镜"]["file"]
    video_path = video_render.job_video_path(job_id, video_name)
    assert video_path is not None and video_path.is_file()
    assert video_render.job_video_path(job_id, "manifest.json") is None
    assert video_render.job_video_path("vr_20000101_000000_0000", video_name) is None
    assert video_render.get_job("../video_render") is None

    revalidated = video_render.revalidate_job(job_id)
    assert revalidated is not None
    assert revalidated["summary"]["ok"] == 1
    assert video_render.revalidate_job("vr_20000101_000000_0000") is None


def test_extract_storyboards_from_text_and_dir_loading():
    storyboard = _tiny_storyboard("代码块分镜")
    text = (
        "请帮我渲染下面这个分镜：\n```json\n"
        + json.dumps(storyboard, ensure_ascii=False)
        + "\n```\n渲染完顺便校验一下。"
    )
    found = video_render.extract_storyboards_from_text(text)
    assert len(found) == 1 and found[0]["name"] == "代码块分镜"
    # 重复文本不重复提取；自然语言里的裸 JSON 也能解析
    inline = "渲染：" + json.dumps(storyboard, ensure_ascii=False)
    assert len(video_render.extract_storyboards_from_text(inline)) == 1
    assert video_render.extract_storyboards_from_text("普通问题，没有分镜") == []

    folder = video_render.STORYBOARD_DIR
    (folder / "a.json").write_text(json.dumps(_tiny_storyboard("目录分镜"), ensure_ascii=False), encoding="utf-8")
    (folder / "b.json").write_text("{broken json", encoding="utf-8")
    entries = video_render.load_storyboards_dir(folder)
    assert len(entries) == 2
    assert entries[0]["storyboard"]["name"] == "目录分镜"
    assert "JSON 解析失败" in entries[1]["error"]


# ---------------------------------------------------------------- 对话节点
def test_video_render_node_inline_json():
    storyboard = _tiny_storyboard("对话渲染")
    question = "帮我渲染这个分镜：" + json.dumps(storyboard, ensure_ascii=False)
    state = {
        "question": question,
        "original_question": question,
        "attachment_ids": [],
        "skill_override": "video_render",
    }
    result = nodes.video_render_node(state)
    assert "视频渲染完成：成功 1 条，失败 0 条" in result["report"]
    payload = result["video_render_result"]
    assert payload["ok"] is True and payload["summary"]["ok"] == 1
    assert result["general_answer"] is True and result["reply_title"] == "视频渲染"
    assert result["trace"][-1]["node"] == "video_render"
    assert (video_render.OUTPUT_DIR / payload["job_id"] / payload["items"][0]["file"]).is_file()


def test_video_render_node_usage_and_dir_batch():
    # 空目录：返回用法说明
    empty = nodes.video_render_node(
        {"question": "视频渲染怎么用", "original_question": "视频渲染怎么用", "attachment_ids": []}
    )
    assert empty["video_render_result"]["items"] == []
    assert "分镜 JSON 最小示例" in empty["report"] and "触发方式" in empty["report"]

    folder = video_render.STORYBOARD_DIR
    (folder / "夏日直播.json").write_text(
        json.dumps(_tiny_storyboard("夏日直播"), ensure_ascii=False), encoding="utf-8"
    )
    (folder / "冬季上新.json").write_text(
        json.dumps(_tiny_storyboard("冬季上新"), ensure_ascii=False), encoding="utf-8"
    )
    # 只问用法：列出已有分镜但不渲染
    listed = nodes.video_render_node(
        {"question": "视频渲染怎么用", "original_question": "视频渲染怎么用", "attachment_ids": []}
    )
    assert listed["video_render_result"]["items"] == []
    assert "当前已有分镜" in listed["report"]

    # 指定分镜名：只渲染命中的那一条
    matched = nodes.video_render_node(
        {"question": "渲染 夏日直播", "original_question": "渲染 夏日直播", "attachment_ids": []}
    )
    assert matched["video_render_result"]["summary"]["total"] == 1
    assert matched["video_render_result"]["items"][0]["name"] == "夏日直播"

    # 批量：渲染目录下全部
    batch = nodes.video_render_node(
        {"question": "批量渲染全部分镜", "original_question": "批量渲染全部分镜", "attachment_ids": []}
    )
    assert batch["video_render_result"]["summary"]["total"] == 2
    assert batch["video_render_result"]["summary"]["ok"] == 2


def test_video_render_node_reads_json_attachment(monkeypatch):
    storyboard = _tiny_storyboard("附件分镜")
    monkeypatch.setattr(
        nodes.attachment_store,
        "get_attachment",
        lambda file_id: (
            {"filename": "storyboard.json", "text": json.dumps(storyboard, ensure_ascii=False)}
            if file_id == "att_demo"
            else None
        ),
    )
    state = {
        "question": "渲染这个分镜",
        "original_question": "渲染这个分镜",
        "attachment_ids": ["att_demo"],
    }
    assert nodes._video_render_requested(state, state["question"], state["original_question"]) is True
    result = nodes.video_render_node(state)
    assert result["video_render_result"]["ok"] is True
    assert result["video_render_result"]["items"][0]["name"] == "附件分镜"


# ---------------------------------------------------------------- HTTP 接口
def test_video_render_api_flow():
    with TestClient(app) as client:
        status = client.get("/video-render/status")
        assert status.status_code == 200
        body = status.json()
        assert body["ready"] is True and body["schema_version"] == 1
        assert body["ffmpeg"]["available"] is True

        bad = client.post(
            "/video-render/storyboards/validate",
            json={"storyboard": {"scenes": []}},
        )
        assert bad.status_code == 200
        assert bad.json()["ok"] is False and bad.json()["errors"]

        good = client.post(
            "/video-render/storyboards/validate",
            json={"storyboard": _tiny_storyboard("接口校验")},
        )
        assert good.status_code == 200 and good.json()["ok"] is True

        # 越界素材目录被拒绝
        escaped = client.post(
            "/video-render/storyboards/validate",
            json={"storyboard": _tiny_storyboard(), "asset_dir": ".."},
        )
        assert escaped.status_code == 400

        rendered = client.post("/video-render/render", json={"storyboard": _tiny_storyboard("接口单条")})
        assert rendered.status_code == 200
        payload = rendered.json()
        assert payload["ok"] is True and payload["summary"]["ok"] == 1
        item = payload["items"][0]
        assert item["validation"]["ok"] is True
        assert item["download_url"].startswith(f"/video-render/jobs/{payload['job_id']}/videos/")
        assert payload["output_dir"].startswith("config/video_render/output/")

        job_id = payload["job_id"]
        job = client.get(f"/video-render/jobs/{job_id}")
        assert job.status_code == 200 and job.json()["job_id"] == job_id
        jobs = client.get("/video-render/jobs")
        assert jobs.status_code == 200 and any(x["job_id"] == job_id for x in jobs.json()["items"])

        video = client.get(item["download_url"])
        assert video.status_code == 200
        assert video.headers["content-type"].startswith("video/mp4")
        assert len(video.content) > 1000
        assert client.get(f"/video-render/jobs/{job_id}/videos/not-exist.mp4").status_code == 404

        revalidated = client.post(f"/video-render/jobs/{job_id}/validate")
        assert revalidated.status_code == 200 and revalidated.json()["ok"] is True

        batched = client.post(
            "/video-render/batch",
            json={
                "storyboards": [
                    _tiny_storyboard("批量成功"),
                    {"name": "批量失败", **TINY, "scenes": [{"duration": 0.5, "image": "missing.png"}]},
                ]
            },
        )
        assert batched.status_code == 200
        batch_payload = batched.json()
        assert batch_payload["summary"]["total"] == 2
        assert batch_payload["summary"]["ok"] == 1 and batch_payload["summary"]["failed"] == 1
        assert batch_payload["ok"] is False

        invalid_render = client.post(
            "/video-render/render",
            json={"storyboard": {"scenes": [{"duration": 9, "color": "#000"}, {"duration": 1}]}},
        )
        assert invalid_render.status_code == 400

        empty_batch = client.post("/video-render/batch", json={})
        assert empty_batch.status_code == 400
        assert client.get("/video-render/jobs/vr_20000101_000000_0000").status_code == 404


def test_cli_script_renders_directory(monkeypatch):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "render_videos.py"
    spec = importlib.util.spec_from_file_location("render_videos_cli", script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    folder = video_render.STORYBOARD_DIR
    (folder / "cli分镜.json").write_text(
        json.dumps(_tiny_storyboard("CLI分镜"), ensure_ascii=False), encoding="utf-8"
    )
    code = module.main(["--dir", str(folder), "--workers", "1"])
    assert code == 0

    # 含非法分镜时返回非 0 退出码
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    assert module.main(["--dir", str(folder), "--workers", "1"]) == 1
    assert module.main(["../outside.json"]) == 2
