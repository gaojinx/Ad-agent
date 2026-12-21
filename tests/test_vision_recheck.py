"""多轮视觉重识别：触发收紧、缓存压缩、分轮笔记、并行、视频选帧与 trace/响应接入。"""

from __future__ import annotations

import gzip
import io
import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

from app.core import attachments, graph, nodes
from app.core.attachments import AttachmentError
from app.core.video_reader import select_frames_for_question, summarize_video_frames


@pytest.fixture(autouse=True)
def clean_attachments():
    attachments.clear()
    yield
    attachments.clear()


def _image_record(
    monkeypatch,
    name: str = "cover.png",
    content: bytes = b"fake-image-bytes",
    mime: str = "image/png",
) -> dict:
    def fake_vision(_content, _mime, usage_sink=None, **kw):
        if usage_sink is not None:
            usage_sink.update(
                {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "model": "视觉模型",
                    "model_id": "vision-x",
                    "weight": 1.0,
                }
            )
        return "| 位置 | 文字 |\n| --- | --- |\n| 左上 | 首次识别 |"

    monkeypatch.setattr(attachments, "_vision_extract", fake_vision)
    return attachments.parse_upload(
        name,
        content,
        mime,
        owner_id="u1",
        question="这张图的标题是什么？",
        conversation_context="用户：帮我看下这条素材",
    )


def _sink_update(sink: dict, prompt: int = 150, completion: int = 30) -> None:
    if sink is None:
        return
    sink.update(
        {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "model": "视觉模型",
            "model_id": "vision-x",
            "weight": 1.0,
        }
    )


def test_visual_trigger_filters_data_questions():
    assert attachments._is_visual_question("这张图里面消耗最高的是哪个计划") is False
    assert attachments._is_visual_question("这个视频里线索成本是多少") is False
    assert attachments._is_visual_question("这条素材消耗多少") is False
    assert attachments._is_visual_question("图片左上角的文字是什么") is True
    assert attachments._is_visual_question("图里写的什么") is True
    assert attachments._is_visual_question("视频里人物穿什么颜色") is True
    assert attachments._is_visual_question("放大看一下图片左上角") is True
    assert attachments._is_visual_question("第3秒字幕写了什么") is True


def test_image_visual_cache_and_multiturn_notes(monkeypatch):
    record = _image_record(monkeypatch)
    base_text = record["text"]
    file_id = record["file_id"]
    assert record["visual_cache"] == "image"
    assert record["vision_rounds"] == 1
    assert record["visual_base_text"] == record["text"]
    assert record["visual_notes"] == []
    assert attachments._visual_image_path(file_id).read_bytes() == b"fake-image-bytes"

    calls: list[dict] = []

    def fake_recheck_vision(_content, _mime, usage_sink=None, **kw):
        calls.append(kw)
        _sink_update(usage_sink, 150, 30)
        if "颜色" in kw.get("question", ""):
            return "主体颜色：亮蓝色"
        return "左上角文字：重新识别为“限时特惠”"

    monkeypatch.setattr(attachments, "_vision_extract", fake_recheck_vision)

    # 普通数据追问不触发，也不消耗视觉 token
    skipped = attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="这张图里面消耗最高的是哪个计划", history=[]
    )
    assert skipped["attempted"] is False
    assert skipped["triggered"] == 0
    assert calls == []

    # 非上传者不能触发重识别
    denied = attachments.recheck_visual_attachments(
        [file_id], owner_id="u2", question="放大看一下图片左上角的文字", history=[]
    )
    assert denied["attempted"] is False
    assert calls == []

    assert attachments.has_pending_visual_recheck([file_id], "u1", "放大看一下图片左上角的文字")
    result = attachments.recheck_visual_attachments(
        [file_id],
        owner_id="u1",
        question="放大看一下图片左上角的文字",
        history=[{"role": "user", "content": "这张图的标题是什么？"}],
        context_summary="更早聊过投放素材",
    )
    assert result["attempted"] is True
    assert result["triggered"] == 1
    assert result["updated"] == 1
    assert result["failed"] == 0
    assert result["updates"][0]["file_id"] == file_id
    assert result["updates"][0]["vision_rounds"] == 2
    assert result["usage"]["total_tokens"] == 180
    assert calls and calls[0]["question"] == "放大看一下图片左上角的文字"
    assert "更早聊过投放素材" in calls[0]["conversation_context"]
    assert "这张图的标题是什么？" in calls[0]["conversation_context"]

    first = attachments.get_attachment(file_id)
    assert first is not None
    # 首次完整识别摘要保留，新识别作为补充观察追加
    assert "首次识别" in first["text"]
    assert "限时特惠" in first["text"]
    assert "【后续追问补充识别】" in first["text"]
    assert first["visual_base_text"] == base_text
    assert first["vision_rounds"] == 2
    assert len(first["visual_notes"]) == 1
    assert first["visual_notes"][0]["question_hash"] == attachments._question_hash(
        "放大看一下图片左上角的文字"
    )
    assert not attachments.has_pending_visual_recheck(
        [file_id], "u1", "放大看一下图片左上角的文字"
    )

    # 再问一个新视觉问题：追加第 2 条笔记，不覆盖首次摘要与第 1 条
    second = attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="图里人物是什么颜色", history=[]
    )
    assert second["attempted"] is True
    updated = attachments.get_attachment(file_id)
    assert updated is not None
    assert updated["vision_rounds"] == 3
    assert len(updated["visual_notes"]) == 2
    assert "限时特惠" in updated["text"] and "亮蓝色" in updated["text"]
    assert "首次识别" in updated["text"]

    # 重复问历史已经识别过的问题：直接复用笔记，不再调用模型
    reused = attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="放大看一下图片左上角的文字", history=[]
    )
    assert reused["attempted"] is False
    assert reused["triggered"] == 0
    assert reused["reused"] == 1
    assert len(calls) == 2

    detail = attachments.describe_attachment(file_id, owner_id="u1")
    assert detail["vision_rounds"] == 3
    assert len(detail["visual_notes"]) == 2
    assert detail["visual_notes"][1]["text"] == "主体颜色：亮蓝色"
    with pytest.raises(AttachmentError):
        attachments.describe_attachment(file_id, owner_id="u2")


def test_image_cache_compressed_to_jpeg_with_limited_side(monkeypatch):
    buffer = io.BytesIO()
    PILImage.new("RGB", (3000, 1000), (120, 180, 240)).save(buffer, format="PNG")
    record = _image_record(
        monkeypatch, name="large.png", content=buffer.getvalue(), mime="image/png"
    )
    assert record["visual_cache"] == "image"
    assert record["mime_type"] == "image/jpeg"
    assert record["original_mime_type"] == "image/png"
    cached = attachments._visual_image_path(record["file_id"]).read_bytes()
    assert cached[:2] == b"\xff\xd8"
    with PILImage.open(io.BytesIO(cached)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 2048
        assert image.size == (2048, 683)


def test_recheck_truncates_long_base_but_keeps_notes(monkeypatch):
    record = _image_record(monkeypatch)
    file_id = record["file_id"]
    stored = attachments.get_attachment(file_id)
    assert stored is not None
    stored["visual_base_text"] = "首" * (attachments.MAX_TEXT_CHARS + 500)
    attachments.put_attachment(stored)

    def fake_recheck(_content, _mime, usage_sink=None, **kw):
        _sink_update(usage_sink)
        return "补充识别结果" * 20

    monkeypatch.setattr(attachments, "_vision_extract", fake_recheck)
    result = attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="放大看左上角文字", history=[]
    )
    assert result["attempted"] is True
    updated = attachments.get_attachment(file_id)
    assert updated is not None
    assert len(updated["text"]) <= attachments.MAX_TEXT_CHARS + 40
    assert "补充识别结果" in updated["text"]
    assert "首次识别内容过长" in updated["text"]


def test_image_recheck_failure_keeps_old_text(monkeypatch):
    record = _image_record(monkeypatch)
    file_id = record["file_id"]
    old_text = record["text"]

    def fail_vision(*args, **kwargs):
        raise RuntimeError("upstream 502")

    monkeypatch.setattr(attachments, "_vision_extract", fail_vision)
    result = attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="再看看图片背景里有什么", history=[]
    )
    assert result["triggered"] == 1
    assert result["attempted"] is False
    assert result["failed"] == 1
    updated = attachments.get_attachment(file_id)
    assert updated is not None
    assert updated["text"] == old_text
    assert updated["vision_rounds"] == 1


def test_recheck_multiple_attachments_in_parallel(monkeypatch):
    first = _image_record(monkeypatch, name="a.png")
    second = _image_record(monkeypatch, name="b.png")
    barrier = threading.Barrier(2, timeout=3)
    lock = threading.Lock()
    calls: list[str] = []

    def concurrent_vision(_content, _mime, usage_sink=None, **kw):
        barrier.wait()
        with lock:
            calls.append(str(kw.get("question") or ""))
        _sink_update(usage_sink, 60, 10)
        return "并发重识别结果"

    monkeypatch.setattr(attachments, "_vision_extract", concurrent_vision)
    result = attachments.recheck_visual_attachments(
        [first["file_id"], second["file_id"]],
        owner_id="u1",
        question="放大看两张图左上角文字",
        history=[],
    )
    assert result["triggered"] == 2
    assert result["updated"] == 2
    assert result["failed"] == 0
    assert result["usage"]["total_tokens"] == 140
    assert sorted(item["file_id"] for item in result["updates"]) == sorted(
        [first["file_id"], second["file_id"]]
    )
    assert len(calls) == 2
    assert "并发重识别结果" in (attachments.get_attachment(first["file_id"]) or {}).get("text", "")
    assert "并发重识别结果" in (attachments.get_attachment(second["file_id"]) or {}).get("text", "")


def test_video_frames_cache_and_recheck(monkeypatch, tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"fake-video")

    def fake_analyze(filename, _path, usage_sink=None, frames_out=None, **_kwargs):
        if frames_out is not None:
            frames_out.extend([(0.0, b"\xff\xd8frame0"), (2.0, b"\xff\xd8frame2")])
        if usage_sink is not None:
            usage_sink.update(
                {
                    "prompt_tokens": 200,
                    "completion_tokens": 50,
                    "total_tokens": 250,
                    "model": "视频模型",
                    "model_id": "video-x",
                    "weight": 2.0,
                }
            )
        return {
            "kind": "video",
            "columns": [],
            "rows": [],
            "row_count": 0,
            "text": f"视频文件：{filename}\n【视频识别结果】\n首次视频识别",
            "truncated": False,
            "video": {
                "duration_sec": 2.0,
                "duration_text": "00:02",
                "width": 320,
                "height": 240,
                "has_audio": False,
                "frame_count": 2,
                "frame_times": ["00:00", "00:02"],
                "model": "视频模型",
                "model_id": "video-x",
            },
        }

    monkeypatch.setattr(attachments, "analyze_video", fake_analyze)
    record = attachments.parse_video_file("clip.mp4", path, 10, owner_id="u1")
    file_id = record["file_id"]
    assert record["visual_cache"] == "frames"
    assert record["vision_rounds"] == 1
    assert attachments._visual_frames_path(file_id).exists()
    assert attachments._read_visual_frames(file_id) == [
        (0.0, b"\xff\xd8frame0"),
        (2.0, b"\xff\xd8frame2"),
    ]

    captured: dict = {}

    def fake_summarize(filename, frames_arg, video_meta=None, usage_sink=None, **kw):
        captured.update(
            {
                "filename": filename,
                "frames": frames_arg,
                "video_meta": video_meta,
                "question": kw.get("question"),
                "conversation_context": kw.get("conversation_context"),
            }
        )
        if usage_sink is not None:
            usage_sink.update(
                {
                    "prompt_tokens": 300,
                    "completion_tokens": 60,
                    "total_tokens": 360,
                    "model": "视频模型",
                    "model_id": "video-x",
                    "weight": 2.0,
                }
            )
        return {
            "text": "视频文件：clip.mp4\n【视频识别结果】\n重新识别：第3秒出现卖点字幕",
            "summary": "重新识别：第3秒出现卖点字幕",
            "video": {
                **dict(video_meta or {}),
                "recheck_frame_count": len(frames_arg),
                "recheck_frame_times": ["00:02"],
                "model": "视频模型",
                "model_id": "video-x",
            },
        }

    monkeypatch.setattr(attachments, "summarize_video_frames", fake_summarize)
    result = attachments.recheck_visual_attachments(
        [file_id],
        owner_id="u1",
        question="仔细看视频第3秒字幕写了什么",
        history=[{"role": "assistant", "content": "首次视频识别"}],
    )
    assert result["attempted"] is True
    assert result["names"] == ["clip.mp4"]
    assert result["usage"]["total_tokens"] == 360
    # 问题指向第 3 秒：只挑选最接近的 2 秒关键帧，不重复发送全部缓存帧
    assert captured["frames"] == [(2.0, b"\xff\xd8frame2")]
    assert captured["question"] == "仔细看视频第3秒字幕写了什么"
    assert "首次视频识别" in captured["conversation_context"]
    assert result["updates"][0]["frame_times"] == ["00:02"]

    updated = attachments.get_attachment(file_id)
    assert updated is not None
    # 首次视频完整摘要保留 + 新识别补充笔记
    assert "首次视频识别" in updated["text"]
    assert "第3秒出现卖点字幕" in updated["text"]
    assert "重点帧：00:02" in updated["text"]
    assert updated["vision_rounds"] == 2
    assert updated["video"]["duration_text"] == "00:02"
    assert updated["video"]["frame_count"] == 2
    assert updated["video"]["frame_times"] == ["00:00", "00:02"]
    assert updated["video"]["recheck_frame_times"] == ["00:02"]


def test_summarize_video_frames_reuses_cached_frames(monkeypatch):
    captured: dict = {}

    def fake_model(frames, usage_sink=None, **kwargs):
        captured.update({"frames": frames, **kwargs})
        if usage_sink is not None:
            usage_sink.update(
                {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                    "model": "视频模型",
                    "model_id": "video-x",
                    "weight": 2.0,
                }
            )
        return "字幕：全新识别结果", "视频模型", "video-x"

    monkeypatch.setattr("app.core.video_reader._analyze_with_model", fake_model)
    sink: dict = {}
    frames = [(0.0, b"\xff\xd8a"), (5.0, b"\xff\xd8b")]
    parsed = summarize_video_frames(
        "clip.mp4",
        frames,
        {"duration_sec": 6.0, "duration_text": "00:06", "width": 320, "height": 240},
        usage_sink=sink,
        question="视频结尾是什么",
        conversation_context="用户：继续看结尾",
    )
    assert captured["frames"] == frames
    assert captured["question"] == "视频结尾是什么"
    assert captured["conversation_context"] == "用户：继续看结尾"
    assert "视频时长：00:06" in parsed["text"]
    assert parsed["summary"] == "字幕：全新识别结果"
    assert "全新识别结果" in parsed["text"]
    assert parsed["video"]["frame_count"] == 2
    assert parsed["video"]["frame_times"] == ["00:00", "00:05"]
    assert parsed["video"]["recheck_frame_count"] == 2
    assert parsed["video"]["recheck_frame_times"] == ["00:00", "00:05"]
    assert parsed["video"]["model"] == "视频模型"
    assert sink["total_tokens"] == 15


def test_select_frames_for_question():
    frames = [
        (0.0, b"0"),
        (2.0, b"2"),
        (5.0, b"5"),
        (10.0, b"10"),
        (30.0, b"30"),
    ]

    def times(question: str) -> list[float]:
        return [ts for ts, _ in select_frames_for_question(frames, question)]

    assert times("第5秒字幕写了什么") == [5.0]
    assert times("仔细看第3秒字幕") == [2.0]
    assert times("1:00 的画面") == [30.0]
    assert times("开头说了什么") == [0.0, 2.0]
    assert times("结尾是什么") == [10.0, 30.0]
    assert times("中间那个画面") == [2.0, 5.0]
    assert times("3到8秒的画面") == [5.0]
    assert times("整体总结一下视频") == [0.0, 2.0, 5.0, 10.0, 30.0]
    assert times("帮我看一下") == [0.0, 2.0, 5.0, 10.0, 30.0]
    assert select_frames_for_question([], "第3秒") == []


def test_clear_removes_visual_sidecars():
    attachments.STORE_DIR.mkdir(parents=True, exist_ok=True)
    file_id = f"f_{uuid.uuid4().hex[:8]}"
    image_path = attachments._visual_image_path(file_id)
    frames_path = attachments._visual_frames_path(file_id)
    image_path.write_bytes(b"img")
    frames_path.write_bytes(b"frames")
    attachments.clear()
    assert not image_path.exists()
    assert not frames_path.exists()


def test_purge_removes_orphan_visual_sidecars(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "STORE_DIR", tmp_path)
    orphan_img = tmp_path / "f_orphan.img"
    orphan_frames = tmp_path / "f_orphan.frames.gz"
    orphan_img.write_bytes(b"x")
    orphan_frames.write_bytes(b"y")
    attachments._purge_store_locked(time.time())
    assert not orphan_img.exists()
    assert not orphan_frames.exists()


def test_store_count_cap_keeps_newest_not_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "STORE_DIR", tmp_path)
    monkeypatch.setattr(attachments, "MAX_ATTACHMENTS", 10)
    monkeypatch.setattr(attachments, "MAX_STORE_BYTES", 10 * 1024 * 1024)
    records = []
    for index in range(3):
        record = attachments.parse_upload(
            f"doc{index}.txt", f"content-{index}".encode(), "text/plain"
        )
        records.append(record)
    for index, record in enumerate(records):
        record["last_accessed_at"] = f"2026-12-20T0{index}:00:00"
    monkeypatch.setattr(attachments, "MAX_ATTACHMENTS", 2)
    attachments._purge_store_locked(time.time())
    assert attachments.get_attachment(records[0]["file_id"]) is None
    assert attachments.get_attachment(records[1]["file_id"]) is not None
    assert attachments.get_attachment(records[2]["file_id"]) is not None


def test_store_byte_cap_evicts_least_recently_used(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "STORE_DIR", tmp_path)
    monkeypatch.setattr(attachments, "MAX_ATTACHMENTS", 10)
    records = []
    for index in range(3):
        record = attachments.parse_upload(
            f"doc{index}.txt", f"content-{index}".encode(), "text/plain"
        )
        file_id = record["file_id"]
        attachments._visual_image_path(file_id).write_bytes(b"x" * 500)
        record["last_accessed_at"] = f"2026-12-20T0{index}:00:00"
        records.append(record)
    ids = [item["file_id"] for item in records]
    total = sum(attachments._attachment_bytes(file_id) for file_id in ids)
    first_size = attachments._attachment_bytes(ids[0])
    # 容量刚好小于总量、但删掉最久未使用的一份后足够放下其余两份
    monkeypatch.setattr(
        attachments, "MAX_STORE_BYTES", total - max(1, first_size // 2)
    )
    attachments._purge_store_locked(time.time())
    assert attachments.get_attachment(ids[0]) is None
    assert not attachments._visual_image_path(ids[0]).exists()
    assert attachments.get_attachment(ids[1]) is not None
    assert attachments.get_attachment(ids[2]) is not None


def test_visual_sidecar_files_are_gzip_json(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, "STORE_DIR", tmp_path)
    file_id = "f_frames_test"
    assert attachments._write_visual_frames(file_id, [(0.0, b"jpeg-bytes")]) is True
    raw = attachments._visual_frames_path(file_id).read_bytes()
    assert raw[:2] == b"\x1f\x8b"
    with gzip.open(attachments._visual_frames_path(file_id), "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    assert payload["frames"][0]["t"] == 0.0
    assert payload["frames"][0]["b64"]
    assert attachments._read_visual_frames(file_id) == [(0.0, b"jpeg-bytes")]


def test_recheck_context_builds_trace_and_meta(monkeypatch):
    monkeypatch.setattr(
        attachments,
        "recheck_visual_attachments",
        lambda *args, **kwargs: {
            "attempted": True,
            "triggered": 2,
            "updated": 1,
            "failed": 1,
            "reused": 0,
            "names": ["cover.png"],
            "updates": [
                {
                    "file_id": "f_1",
                    "filename": "cover.png",
                    "kind": "image",
                    "vision_rounds": 2,
                    "vision_updated_at": "2026-12-21T10:00:00",
                    "frame_times": [],
                }
            ],
            "elapsed_ms": 123.4,
            "usage": {
                "prompt_tokens": 150,
                "completion_tokens": 30,
                "total_tokens": 180,
                "model": "视觉模型",
                "model_id": "vision-x",
                "weight": 1.5,
            },
        },
    )
    traces, meta = graph._recheck_visual_context(
        ["f_1"], "u1", "再看看图片里的文字", [{"role": "user", "content": "旧问题"}], "摘要"
    )
    assert len(traces) == 1
    entry = traces[0]
    assert entry["node"] == "vision_recheck"
    assert entry["status"] == "success"
    assert entry["tokens"] == {
        "prompt_tokens": 150,
        "completion_tokens": 30,
        "total_tokens": 180,
    }
    assert entry["model_name"] == "视觉模型"
    assert entry["model"] == "vision-x"
    assert entry["elapsed_ms"] == 123.4
    assert entry["triggered"] == 2 and entry["updated"] == 1 and entry["failed"] == 1
    assert "1 个失败" in entry["summary"]
    assert meta["updates"][0]["file_id"] == "f_1"
    assert meta["updates"][0]["vision_rounds"] == 2


def test_recheck_context_failed_trace(monkeypatch):
    monkeypatch.setattr(
        attachments,
        "recheck_visual_attachments",
        lambda *args, **kwargs: {
            "attempted": False,
            "triggered": 1,
            "updated": 0,
            "failed": 1,
            "reused": 0,
            "names": [],
            "updates": [],
            "elapsed_ms": 25.0,
            "usage": None,
        },
    )
    traces, meta = graph._recheck_visual_context(["f_1"], "u1", "放大看左上角", [], "")
    assert len(traces) == 1
    assert traces[0]["status"] == "failed"
    assert "沿用首次识别结果" in traces[0]["summary"]
    assert traces[0]["tokens"]["total_tokens"] == 0
    assert meta["failed"] == 1
    assert meta["updated"] == 0


def test_public_response_includes_vision_recheck():
    response = graph.public_response(
        {
            "request_id": "req-1",
            "question": "放大看左上角",
            "intent": "in_scope",
            "report": "ok",
            "vision_recheck": {
                "triggered": 1,
                "updated": 1,
                "updates": [{"file_id": "f_1", "filename": "cover.png", "vision_rounds": 2}],
            },
        }
    )
    assert response["vision_recheck"]["updated"] == 1
    assert response["vision_recheck"]["updates"][0]["file_id"] == "f_1"


class _FakeAttachmentLLM:
    available = True
    last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def chat(self, *args, **kwargs):
        return "## 结论\n图片左上角写着限时特惠。"


def test_run_agent_merges_recheck_trace_and_meta(monkeypatch):
    record = attachments.parse_upload("note.txt", b"plain text", "text/plain")
    monkeypatch.setattr(nodes, "llm_client", _FakeAttachmentLLM())
    monkeypatch.setattr(
        attachments,
        "recheck_visual_attachments",
        lambda *args, **kwargs: {
            "attempted": True,
            "triggered": 1,
            "updated": 1,
            "failed": 0,
            "reused": 0,
            "names": ["cover.png"],
            "updates": [
                {
                    "file_id": record["file_id"],
                    "filename": "cover.png",
                    "kind": "image",
                    "vision_rounds": 2,
                    "vision_updated_at": "2026-12-21T10:00:00",
                    "frame_times": [],
                }
            ],
            "elapsed_ms": 88.0,
            "usage": {
                "prompt_tokens": 80,
                "completion_tokens": 20,
                "total_tokens": 100,
                "model": "视觉模型",
                "model_id": "vision-x",
                "weight": 1.0,
            },
        },
    )
    result = graph.run_agent(
        "再看看图片里的文字",
        attachment_ids=[record["file_id"]],
        user_id="u1",
    )
    nodes_in_trace = [item["node"] for item in result["trace"]]
    assert "vision_recheck" in nodes_in_trace
    assert "answer_attachment" in nodes_in_trace
    recheck = next(item for item in result["trace"] if item["node"] == "vision_recheck")
    assert recheck["tokens"]["prompt_tokens"] == 80
    assert recheck["tokens"]["completion_tokens"] == 20
    assert recheck["tokens"]["total_tokens"] == 100
    assert recheck["status"] == "success"
    assert result["vision_recheck"]["updated"] == 1
    assert result["vision_recheck"]["updates"][0]["vision_rounds"] == 2


def test_file_detail_endpoint_returns_notes_and_enforces_owner(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main as main_module

    record = _image_record(monkeypatch)
    file_id = record["file_id"]

    def fake_recheck(_content, _mime, usage_sink=None, **kw):
        _sink_update(usage_sink)
        return "补充识别：左上角有品牌 logo"

    monkeypatch.setattr(attachments, "_vision_extract", fake_recheck)
    attachments.recheck_visual_attachments(
        [file_id], owner_id="u1", question="放大看左上角的 logo", history=[]
    )

    client = TestClient(main_module.app)
    overrides = main_module.app.dependency_overrides
    overrides[main_module.require_api_token] = lambda: None
    overrides[main_module.memory_user] = lambda: "u1"
    try:
        ok = client.get(f"/files/{file_id}")
        assert ok.status_code == 200, ok.text
        payload = ok.json()
        assert payload["file_id"] == file_id
        assert payload["vision_rounds"] == 2
        assert payload["visual_notes"][0]["question"] == "放大看左上角的 logo"
        assert "首次识别" in payload["text"] and "品牌 logo" in payload["text"]

        overrides[main_module.memory_user] = lambda: "u2"
        denied = client.get(f"/files/{file_id}")
        assert denied.status_code == 403
        missing = client.get("/files/f_not_exists")
        assert missing.status_code == 404
    finally:
        overrides.pop(main_module.require_api_token, None)
        overrides.pop(main_module.memory_user, None)


def test_stream_emits_vision_node_start_and_response_meta(monkeypatch):
    trace_entry = {
        "node": "vision_recheck",
        "elapsed_ms": 66.0,
        "summary": "按本轮问题重新识别画面：cover.png",
        "status": "success",
        "tokens": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        "model_name": "视觉模型",
        "model": "vision-x",
    }
    meta = {
        "triggered": 1,
        "updated": 1,
        "failed": 0,
        "reused": 0,
        "updates": [
            {
                "file_id": "f_1",
                "filename": "cover.png",
                "kind": "image",
                "vision_rounds": 2,
                "vision_updated_at": "2026-12-21T10:00:00",
                "frame_times": [],
            }
        ],
    }
    monkeypatch.setattr(graph, "_prepare_context", lambda *a, **k: (
        SimpleNamespace(question="再看看图片里的文字", hint=""),
        [],
        "",
        {},
    ))
    monkeypatch.setattr(graph, "_attachments_for_turn", lambda *a, **k: ["f_1"])
    monkeypatch.setattr(graph, "_inherited_range", lambda _resolved: None)
    monkeypatch.setattr(attachments, "has_pending_visual_recheck", lambda *a, **k: True)
    monkeypatch.setattr(
        graph, "_recheck_visual_context", lambda *a, **k: ([trace_entry], meta)
    )
    monkeypatch.setattr(attachments, "build_attachment_context", lambda *a, **k: ("资料", ["cover.png"]))
    monkeypatch.setattr(graph.context_store, "remember_attachments", lambda *a, **k: None)

    def fake_initial_state(question, request_id, session_id, *_args, **kwargs):
        return {
            "trace": list(kwargs.get("trace") or []),
            "question": question,
            "request_id": request_id,
            "session_id": session_id,
            "report": "",
        }

    monkeypatch.setattr(graph, "_initial_state", fake_initial_state)

    class _FakeGraph:
        def stream(self, initial, stream_mode=None):
            yield "values", {**initial, "report": "左上角写着限时特惠。", "intent": "in_scope"}

    monkeypatch.setattr(graph, "get_graph", lambda: _FakeGraph())
    monkeypatch.setattr(
        graph,
        "_finalize",
        lambda result, original, request_id, *_a, **_k: {
            **result,
            "request_id": request_id,
            "question": original,
            "latency_ms": 12.0,
            "created_at": "2026-12-21T10:00:00",
        },
    )

    events = list(
        graph._stream_agent_events(
            "再看看图片里的文字",
            request_id="req-stream-1",
            attachment_ids=["f_1"],
            user_id="u1",
        )
    )
    assert events[0]["type"] == "node_start"
    assert events[0]["node"] == "vision_recheck"
    assert events[0]["status"] == "running"
    assert "重新识别画面" in events[0]["summary"]
    node_events = [item for item in events if item.get("type") == "node"]
    assert any(item["node"] == "vision_recheck" and item["status"] == "success" for item in node_events)
    done = next(item for item in events if item.get("type") == "done")
    assert done["response"]["vision_recheck"]["updated"] == 1
    assert done["response"]["vision_recheck"]["updates"][0]["vision_rounds"] == 2
    assert done["response"]["report"] == "左上角写着限时特惠。"
