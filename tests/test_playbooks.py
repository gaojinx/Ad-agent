"""自定义流程（Playbook）：指令解析、存储、自动匹配与逐步执行。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import actions, nodes, playbooks
from app.main import app


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(playbooks, "PLAYBOOKS_FILE", tmp_path / "playbooks.json")
    playbooks.clear()
    yield
    playbooks.clear()


# ---------------------------------------------------------------- 指令解析
def test_parse_teach_run_list_delete_commands():
    taught = actions.detect_playbook_command(
        "记住流程：异常检查，第一步查最近7天各计划消耗，"
        "第二步找出线索成本超过100的计划，第三步对比上周"
    )
    assert taught is not None and taught.type == "create_playbook"
    assert taught.playbook_name == "异常检查"
    assert len(taught.playbook_steps) == 3
    assert "查最近7天各计划消耗" in taught.playbook_steps[0]

    numbered = actions.detect_playbook_command(
        "以后遇到投放异常就这样：1. 查昨天消耗 2. 查异常计划 3. 出报告"
    )
    assert numbered is not None and numbered.type == "create_playbook"
    assert numbered.playbook_name == "投放异常"
    assert len(numbered.playbook_steps) == 3

    run = actions.detect_playbook_command("执行异常检查流程")
    assert run is not None and run.type == "run_playbook"
    assert run.question == "异常检查"

    listed = actions.detect_playbook_command("流程列表")
    assert listed is not None and listed.type == "list_playbooks"

    deleted = actions.detect_playbook_command("删除异常检查流程")
    assert deleted is not None and deleted.type == "delete_playbook"
    assert deleted.question == "异常检查"

    saved = actions.detect_playbook_command("把刚才的问答保存为流程")
    assert saved is not None and saved.type == "save_playbook_from_session"

    # 普通数据问题不被误判为流程指令
    assert actions.detect_playbook_command("上周各计划消耗是多少") is None


def test_parse_sequential_connectors():
    action = actions.detect_playbook_command(
        "先查昨天消耗，然后查异常计划，最后出报告，记住这个流程"
    )
    assert action is not None and action.type == "create_playbook"
    steps = list(action.playbook_steps)
    assert len(steps) == 3
    assert all("然后" not in step and "记住" not in step for step in steps)


# ---------------------------------------------------------------- 存储与匹配
def test_create_match_and_owner_isolation():
    created = playbooks.create_playbook(
        "异常检查", ["查消耗", "查异常", "出报告"], owner_id="alice"
    )
    assert created["name"] == "异常检查"
    assert len(created["steps"]) == 3
    assert created["keywords"]  # 名字自动进关键词

    # 本人问句命中 → 自动触发
    matched = playbooks.match_playbook("帮我做一下异常检查", owner_id="alice")
    assert matched is not None and matched["name"] == "异常检查"
    # 别人问同样的话不命中（按账号隔离）
    assert playbooks.match_playbook("帮我做一下异常检查", owner_id="bob") is None
    # 弱指令（只出现「流程」两个字）不自动触发
    assert playbooks.match_playbook("流程", owner_id="alice") is None

    # 同名再教一次 = 更新而不是新增
    again = playbooks.create_playbook(
        "异常检查", ["查消耗", "查异常", "对比上周", "出报告"], owner_id="alice"
    )
    items = playbooks.list_playbooks(owner_id="alice")
    assert len(items) == 1 and len(items[0]["steps"]) == 4
    assert again["id"] == created["id"]


def test_update_delete_and_enable():
    created = playbooks.create_playbook("周报", ["汇总", "对比", "报告"], owner_id="u1")
    updated = playbooks.update_playbook(created["id"], enabled=False, owner_id="u1")
    assert updated is not None and updated["enabled"] is False
    # 停用后不再自动匹配
    assert playbooks.match_playbook("跑一下周报", owner_id="u1") is None
    # 越权更新/删除返回 None/False
    assert playbooks.update_playbook(created["id"], enabled=True, owner_id="u2") is None
    assert playbooks.delete_playbook(created["id"], owner_id="u2") is False
    assert playbooks.delete_playbook(created["id"], owner_id="u1") is True
    assert playbooks.list_playbooks(owner_id="u1") == []


# ---------------------------------------------------------------- 执行
def _fake_graph(monkeypatch, reports=None, fail_steps=()):
    reports = reports or {}
    calls: list[str] = []

    def fake_run(question, **kwargs):
        calls.append(question)
        if question in fail_steps:
            raise RuntimeError("boom")
        return {"report": reports.get(question, f"「{question}」的结论"), "rows": [{}] * 2}

    import app.core.graph as graph

    monkeypatch.setattr(graph, "run_agent", fake_run)
    return calls


def test_run_playbook_executes_steps_in_order(monkeypatch):
    playbook = playbooks.create_playbook(
        "异常检查", ["查消耗", "查异常", "出报告"], owner_id="alice"
    )
    calls = _fake_graph(monkeypatch)
    progress: list[tuple[int, bool]] = []

    result = playbooks.run_playbook(
        playbook,
        user_id="alice",
        on_step=lambda i, total, step, done: progress.append((i, done)),
    )
    assert calls == ["查消耗", "查异常", "出报告"]
    assert "「查消耗」的结论" in result["report"]
    assert "步骤一" in result["report"] and "步骤三" in result["report"]
    assert result["playbook"]["failed"] == 0
    # 进度回调：每步开始+结束各一次
    assert progress == [(0, False), (0, True), (1, False), (1, True), (2, False), (2, True)]
    # 使用计数回写
    assert playbooks.list_playbooks(owner_id="alice")[0]["use_count"] == 1


def test_run_playbook_step_failure_does_not_abort(monkeypatch):
    playbook = playbooks.create_playbook(
        "容错流程", ["查消耗", "查异常", "出报告"], owner_id="alice"
    )
    _fake_graph(monkeypatch, fail_steps=("查异常",))
    result = playbooks.run_playbook(playbook, user_id="alice")
    assert result["playbook"]["failed"] == 1
    assert "执行失败" in result["report"]
    assert "「出报告」的结论" in result["report"]  # 后续步骤照常执行


def test_intent_auto_matches_playbook_and_depth_guard(monkeypatch):
    playbooks.create_playbook("异常检查", ["查消耗", "查异常"], owner_id="alice")
    # 深度 0：命中流程 → 路由到 run_playbook 动作
    state = {"question": "帮我做一下异常检查", "user_id": "alice", "trace": []}
    routed = nodes.intent_node(state)
    assert routed.get("action_type") == "run_playbook"
    assert routed.get("action_playbook_id")
    # 深度 1（流程步骤内部）：不再触发匹配，走正常问答链
    state_depth = {
        "question": "帮我做一下异常检查",
        "user_id": "alice",
        "playbook_depth": 1,
        "trace": [],
    }
    routed_depth = nodes.intent_node(state_depth)
    assert routed_depth.get("action_type") != "run_playbook"


def test_action_run_playbook_via_chat(monkeypatch):
    playbooks.create_playbook("异常检查", ["查消耗", "查异常"], owner_id="alice")
    calls = _fake_graph(monkeypatch)
    result = nodes.action_node(
        {
            "action_type": "run_playbook",
            "action_playbook_name": "异常检查",
            "user_id": "alice",
            "trace": [],
        }
    )
    assert calls == ["查消耗", "查异常"]
    assert "流程「异常检查」执行完成" in result["report"]
    assert result["playbook"]["steps"] == ["查消耗", "查异常"]


def test_action_create_and_fallback_hint():
    result = nodes.action_node(
        {
            "action_type": "create_playbook",
            "action_playbook_name": "异常检查",
            "action_playbook_steps": ["查消耗", "查异常", "出报告"],
            "user_id": "alice",
            "trace": [],
        }
    )
    assert "已记住流程「异常检查」" in result["report"]
    assert playbooks.list_playbooks(owner_id="alice")[0]["name"] == "异常检查"

    # 步骤不足时反问补充
    hint = nodes.action_node(
        {"action_type": "create_playbook", "action_playbook_name": "半成品", "user_id": "alice", "trace": []}
    )
    assert "没拆出至少两个步骤" in hint["report"]


def test_save_recent_as_playbook(monkeypatch):
    from app.core import context as context_store

    turns = [
        {"question": "查昨天消耗", "answer": "结论A"},
        {"question": "查异常计划", "answer": "结论B"},
        {"question": "出报告", "answer": "结论C"},
    ]
    monkeypatch.setattr(
        context_store, "load_turns", lambda *a, **kw: turns
    )
    created = playbooks.save_recent_as_playbook("sess-1", owner_id="alice", name="复盘")
    assert created["name"] == "复盘"
    assert created["steps"] == ["查昨天消耗", "查异常计划", "出报告"]
    assert created["source"] == "session"

    # 只有一轮问答时拒绝（单问题应走技能）
    monkeypatch.setattr(
        context_store, "load_turns", lambda *a, **kw: turns[:1]
    )
    with pytest.raises(playbooks.PlaybookError):
        playbooks.save_recent_as_playbook("sess-1", owner_id="alice")


# ---------------------------------------------------------------- API
def test_playbook_api_crud_and_run(monkeypatch):
    client = TestClient(app)
    headers = {"X-User-Id": "alice"}
    created = client.post(
        "/playbooks",
        headers=headers,
        json={"name": "异常检查", "steps": ["查消耗", "查异常", "出报告"]},
    )
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    assert item["name"] == "异常检查"

    listed = client.get("/playbooks", headers=headers)
    assert listed.status_code == 200
    assert [entry["name"] for entry in listed.json()["items"]] == ["异常检查"]

    # 他人不可见、不可改、不可删
    other = {"X-User-Id": "bob"}
    assert [entry["name"] for entry in client.get("/playbooks", headers=other).json()["items"]] == []
    assert client.put(f"/playbooks/{item['id']}", headers=other, json={"enabled": False}).status_code == 404
    assert client.delete(f"/playbooks/{item['id']}", headers=other).status_code == 404

    updated = client.put(
        f"/playbooks/{item['id']}", headers=headers, json={"enabled": False}
    )
    assert updated.status_code == 200 and updated.json()["item"]["enabled"] is False
    # 停用后执行被拒
    assert (
        client.post(f"/playbooks/{item['id']}/run", headers=headers).status_code == 400
    )
    client.put(f"/playbooks/{item['id']}", headers=headers, json={"enabled": True})

    calls = _fake_graph(monkeypatch)
    run = client.post(f"/playbooks/{item['id']}/run", headers=headers)
    assert run.status_code == 200, run.text
    assert calls == ["查消耗", "查异常", "出报告"]
    assert "流程「异常检查」执行完成" in run.json()["report"]

    assert client.delete(f"/playbooks/{item['id']}", headers=headers).status_code == 200
    assert client.post(f"/playbooks/{item['id']}/run", headers=headers).status_code == 404


def test_playbook_run_in_public_response(monkeypatch):
    """chat 入口跑流程：合成报告 + playbook 元信息随响应返回（前端可标注）。"""
    playbooks.create_playbook("异常检查", ["查消耗", "查异常"], owner_id="alice")
    _fake_graph(monkeypatch)
    from app.core.graph import public_response

    state = {
        "action_type": "run_playbook",
        "action_playbook_name": "异常检查",
        "user_id": "alice",
        "trace": [],
    }
    result = nodes.action_node(state)
    payload = public_response({**result, "question": "执行异常检查流程", "request_id": "r1"})
    assert payload["playbook"]["name"] == "异常检查"
    assert "流程「异常检查」执行完成" in payload["report"]
