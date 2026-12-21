"""流式会话注册表：断线续传、去重启动与停止。"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.core.stream_sessions import StreamRegistry


def _wait_for_done(session, timeout: float = 2.0) -> None:
    deadline = time.time() + timeout
    while not session.done and time.time() < deadline:
        session.wait_after(session.count, timeout=0.05)
    assert session.done


def test_reconnect_replays_only_missing_events_and_does_not_rerun():
    calls = 0

    def producer(_session):
        nonlocal calls
        calls += 1
        yield {"type": "node", "node": "intent"}
        yield {"type": "node", "node": "gen_sql"}
        yield {"type": "done", "response": {"report": "ok"}}

    registry = StreamRegistry()
    session = registry.get_or_start("stream-1", "fp-1", producer)
    _wait_for_done(session)

    first, done = session.wait_after(0)
    assert done is True
    assert [event.get("node") for _, event in first if event.get("type") == "node"] == [
        "intent",
        "gen_sql",
    ]
    assert [seq for seq, _ in first] == [1, 2, 3]

    # 模拟客户端已收到第 1 条，重连只要第 2 条及之后
    replay, done = registry.get_or_start("stream-1", "fp-1", producer).wait_after(1)
    assert done is True
    assert [seq for seq, _ in replay] == [2, 3]
    assert calls == 1


def test_same_request_id_with_different_payload_is_rejected():
    registry = StreamRegistry()
    registry.get_or_start("stream-2", "fp-a", lambda _session: iter([]))
    with pytest.raises(ValueError):
        registry.get_or_start("stream-2", "fp-b", lambda _session: iter([]))


def test_cancel_stops_background_producer():
    def producer(_session):
        for index in range(200):
            time.sleep(0.01)
            yield {"type": "node", "node": f"n{index}"}

    registry = StreamRegistry()
    session = registry.get_or_start("stream-3", "fp", producer)
    assert registry.cancel("stream-3") is True
    _wait_for_done(session)
    assert session.events[-1] == {"type": "error", "message": "已停止生成"}


def test_http_stream_replay_does_not_rerun_agent(monkeypatch):
    calls = 0

    def fake_stream_agent(question, **kwargs):
        nonlocal calls
        calls += 1
        yield {"type": "node", "node": "intent", "status": "ok", "duration_ms": 1, "summary": ""}
        yield {"type": "node", "node": "gen_sql", "status": "ok", "duration_ms": 1, "summary": ""}
        yield {"type": "done", "response": {"request_id": kwargs.get("request_id"), "report": "ok"}}

    monkeypatch.setattr(main, "stream_agent", fake_stream_agent)
    client = TestClient(main.app)
    payload = {"question": "测试断线续传", "request_id": "http-stream-replay-1"}

    first = client.post("/chat/stream", json=payload)
    assert first.status_code == 200
    assert "id: 1" in first.text and "id: 2" in first.text and "id: 3" in first.text

    resumed = client.post(
        "/chat/stream",
        json=payload,
        headers={"Last-Event-ID": "1"},
    )
    assert resumed.status_code == 200
    assert "id: 1" not in resumed.text
    assert "id: 2" in resumed.text and "id: 3" in resumed.text
    assert calls == 1


def test_http_stream_rejects_request_id_reuse_with_different_payload(monkeypatch):
    def fake_stream_agent(question, **kwargs):
        yield {"type": "done", "response": {"report": "ok"}}

    monkeypatch.setattr(main, "stream_agent", fake_stream_agent)
    client = TestClient(main.app)
    request_id = "http-stream-conflict-1"
    assert client.post("/chat/stream", json={"question": "问题 A", "request_id": request_id}).status_code == 200
    conflict = client.post("/chat/stream", json={"question": "问题 B", "request_id": request_id})
    assert conflict.status_code == 409


def test_http_stream_status_reports_resumable_session(monkeypatch):
    def fake_stream_agent(question, **kwargs):
        yield {"type": "done", "response": {"report": "ok"}}

    monkeypatch.setattr(main, "stream_agent", fake_stream_agent)
    client = TestClient(main.app)
    request_id = "http-stream-status-1"
    assert client.post(
        "/chat/stream", json={"question": "状态测试", "request_id": request_id}
    ).status_code == 200
    res = client.get(f"/chat/stream/{request_id}/status")
    assert res.status_code == 200
    data = res.json()
    assert data["exists"] is True
    assert data["done"] is True

    missing = client.get("/chat/stream/no-such-stream/status")
    assert missing.status_code == 200
    assert missing.json()["exists"] is False
