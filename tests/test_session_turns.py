"""管理员「全部会话」轮次接口不返回 SQL/改写语句。"""

from __future__ import annotations

from app.core import context as context_store
from app.main import TurnDeleteRequest, delete_session_turns, session_turns


class _Admin:
    id = "admin-1"
    username = "admin"
    role = "super_admin"


def _fake_turns(*_args, **_kwargs):
    return [
        {
            "seq": 1,
            "question": "最近 7 天消耗",
            "rewritten": "改写后的内部问题",
            "answer": "结论正文",
            "sql": "SELECT sum(cost) FROM ad_stat",
            "intent": "data",
            "created_at": "2026-12-17 10:00:00",
            "request_id": "rid-1",
            "feedback": "up",
            "response": {
                "question": "最近 7 天消耗",
                "report": "结论正文",
                "intent": "in_scope",
                "attachments": ["投报表.xlsx"],
                "follow_up": "可以继续看渠道拆分",
                "sql": "SELECT sum(cost) FROM ad_stat",
                "sql_valid": True,
                "tables_used": ["ad_stat"],
                "rows": [{"cost": 12345}],
                "trace": [{"node": "sql", "detail": "SELECT secret"}],
                "reasoning": "内部推理",
                "context_meta": {"tables": ["ad_stat"]},
            },
        }
    ]


def test_all_scope_turns_strip_sql_and_rewritten(monkeypatch):
    monkeypatch.setattr(context_store, "load_turns", _fake_turns)
    result = session_turns("session-1", limit=50, scope="all", user=_Admin())
    turn = result["turns"][0]
    assert "sql" not in turn
    assert "rewritten" not in turn
    assert turn["question"] == "最近 7 天消耗"
    assert turn["answer"] == "结论正文"
    assert turn["request_id"] == "rid-1"
    # 完整响应只保留问答安全字段，结果行 / SQL / 思考过程 / 上下文元数据不返回给管理员视图
    assert turn["response"] == {
        "question": "最近 7 天消耗",
        "report": "结论正文",
        "intent": "in_scope",
        "attachments": ["投报表.xlsx"],
        "follow_up": "可以继续看渠道拆分",
    }


def test_mine_scope_keeps_sql_for_history_restore(monkeypatch):
    monkeypatch.setattr(context_store, "load_turns", _fake_turns)
    result = session_turns("session-1", limit=50, scope="mine", user=_Admin())
    assert result["turns"][0]["sql"] == "SELECT sum(cost) FROM ad_stat"


def test_delete_turns_forwards_identifiers_and_owner(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_delete(session_id, *, request_ids=None, seqs=None, owner_id=None):
        captured.update(
            {"session_id": session_id, "request_ids": request_ids, "seqs": seqs, "owner_id": owner_id}
        )
        return 2

    monkeypatch.setattr(context_store, "delete_turns", _fake_delete)
    result = delete_session_turns(
        "session-1",
        payload=TurnDeleteRequest(request_ids=["rid-1"], seqs=[2]),
        user_id="user-1",
    )
    assert result == {"removed": 2}
    assert captured == {
        "session_id": "session-1",
        "request_ids": ["rid-1"],
        "seqs": [2],
        "owner_id": "user-1",
    }
