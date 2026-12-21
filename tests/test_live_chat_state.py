"""对话实时状态（排队追问 + 正在回复的一轮）：落库清洗、过期清理与接口测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.core import live_chat


@pytest.fixture(autouse=True)
def _memory_mode(monkeypatch):
    """单元测试不连 MySQL：强制进程内存降级，并清空残留。"""
    monkeypatch.setattr(live_chat, "ensure_schema", lambda: False)
    live_chat.clear_memory()
    yield
    live_chat.clear_memory()


def _snapshot() -> dict:
    return {
        "activeConversationId": "conv-1",
        "active": {
            "conversationId": "conv-1",
            "conversationTitle": "投放分析",
            "userMessage": {
                "id": "u-1",
                "role": "user",
                "text": "最近 7 天消耗",
                "status": "success",
                "ts": 1,
            },
            "assistantMessage": {
                "id": "a-1",
                "role": "assistant",
                "text": "",
                "status": "pending",
                "ts": 2,
                "requestId": "req-1",
            },
            "payload": {
                "question": "最近 7 天消耗",
                "session_id": "conv-1",
                "thinking_mode": "fast",
            },
            "requestId": "req-1",
            "attachmentIds": ["f_1"],
        },
        "queue": [
            {"id": "q-1", "text": "再按渠道拆分"},
        ],
    }


def test_save_get_clear_and_owner_isolation():
    saved = live_chat.save_state("user-a", _snapshot())
    assert saved["active"]["requestId"] == "req-1"
    assert saved["queue"][0]["text"] == "再按渠道拆分"
    assert saved["savedAt"] > 0

    assert live_chat.get_state("user-a")["active"]["conversationId"] == "conv-1"
    # 按账号隔离：另一个账号看不到
    assert live_chat.get_state("user-b") == {}

    live_chat.clear_state("user-a")
    assert live_chat.get_state("user-a") == {}


def test_normalize_strips_local_fields_and_caps_items():
    raw = {
        "queue": [
            {
                "id": f"q-{index}",
                "text": f"问题 {index}",
                "attachments": [
                    {
                        "id": "f_uploaded",
                        "file_id": "file-1",
                        "name": "a.png",
                        "preview_url": "blob:http://local/1",
                        "file": {"binary": True},
                    },
                    {"id": "local-only", "name": "b.png", "preview_url": "blob:x"},
                ],
            }
            for index in range(60)
        ]
    }
    state = live_chat.normalize_state(raw)
    assert len(state["queue"]) == live_chat._MAX_QUEUE
    attachments = state["queue"][0]["attachments"]
    assert attachments == [{"id": "f_uploaded", "file_id": "file-1", "name": "a.png"}]
    # 空状态（没有进行中也没有排队）返回 {} 并清空已有记录
    live_chat.save_state("user-a", _snapshot())
    assert live_chat.save_state("user-a", {"active": None, "queue": []}) == {}
    assert live_chat.get_state("user-a") == {}


def test_normalize_rejects_oversized_payload():
    huge = {"queue": [{"id": f"q-{i}", "text": "长" * 4000} for i in range(40)]}
    with pytest.raises(ValueError, match="过大"):
        live_chat.normalize_state(huge)


def test_expired_state_is_removed(monkeypatch):
    live_chat.save_state("user-a", _snapshot())
    future = live_chat._now_ms() + live_chat._TTL_MS + 1000
    monkeypatch.setattr(live_chat, "_now_ms", lambda: future)
    assert live_chat.get_state("user-a") == {}


def test_live_state_api_roundtrip():
    client = TestClient(main.app)
    assert client.get("/chat/live-state").json()["state"] == {}

    put = client.put("/chat/live-state", json={"state": _snapshot()})
    assert put.status_code == 200
    assert put.json()["state"]["active"]["requestId"] == "req-1"

    got = client.get("/chat/live-state").json()["state"]
    assert got["active"]["conversationId"] == "conv-1"
    assert got["queue"][0]["id"] == "q-1"

    huge = {"queue": [{"id": f"q-{i}", "text": "长" * 4000} for i in range(40)]}
    assert client.put("/chat/live-state", json={"state": huge}).status_code == 400

    assert client.delete("/chat/live-state").status_code == 200
    assert client.get("/chat/live-state").json()["state"] == {}
