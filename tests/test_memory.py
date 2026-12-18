from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import memory


@pytest.fixture(autouse=True)
def isolated_memory(monkeypatch):
    settings = SimpleNamespace(
        memory_enabled=True,
        memory_min_importance=0.65,
        memory_ttl_days=180,
        memory_max_items_per_user=100,
        memory_top_k=6,
        memory_max_prompt_chars=900,
        memory_require_user=False,
    )
    monkeypatch.setattr(memory, "get_settings", lambda: settings)
    monkeypatch.setattr(memory, "_ensure_table", lambda: False)
    monkeypatch.setattr(memory, "_embed", lambda texts: [None for _ in texts])
    memory.clear()
    yield
    memory.clear()


def test_memory_is_isolated_by_user():
    assert memory.remember("user-a", "记住我只看抖音渠道") is not None
    assert memory.search("user-a", "抖音")
    assert memory.search("user-b", "抖音") == []


def test_sensitive_content_is_rejected():
    assert memory.remember("user-a", "记住我的手机号是 13800138000") is None
    assert memory.remember("user-a", "记住密码：abc12345") is None


def test_exact_duplicate_is_merged():
    first = memory.remember("user-a", "以后默认用千川后台数据")
    second = memory.remember("user-a", "以后默认用千川后台数据")
    assert first is not None and second is not None
    assert first["id"] == second["id"]
    assert len(memory.list_memories("user-a")) == 1


def test_low_importance_is_not_stored():
    assert memory.remember("user-a", "今天天气不错") is None
    assert memory.remember("user-a", "今天消耗是多少？") is None


def test_question_is_not_extracted_as_memory():
    assert memory.extract_candidate("我的计划是什么？") is None
    assert memory.extract_candidate("记住我只要近 30 天的数据") is not None


def test_delete_and_clear_are_soft():
    item = memory.remember("user-a", "记住我优先看 ROAS")
    assert item is not None
    assert memory.delete_memory("user-a", item["id"]) is True
    assert memory.search("user-a", "ROAS") == []
    assert memory.clear_memories("user-a") == 0


def test_prompt_is_scoped_and_bounded():
    memory.remember("user-a", "记住我只看抖音渠道")
    memory.remember("user-b", "记住我只看小红书渠道")
    prompt, count = memory.prompt_for("user-a", "渠道")
    assert count == 1
    assert "抖音" in prompt
    assert "小红书" not in prompt
    assert len(prompt) <= 900


def test_graph_injects_memory_and_reports_meta(monkeypatch):
    from app.core import context as context_store
    from app.core import graph

    class Resolved:
        question = "抖音消耗"
        hint = ""
        slots: dict = {}
        mode = "standalone"

    monkeypatch.setattr(
        context_store,
        "prepare_for_prompt",
        lambda _session, owner_id=None: (None, [], "", {"tokens": 0, "ratio": 0}),
    )
    monkeypatch.setattr(context_store, "resolve_question", lambda _ctx, question: Resolved())
    monkeypatch.setattr(memory, "prompt_for", lambda _user, _query: ("【长期记忆】\n- 只看抖音", 1))

    resolved, _history, summary, meta = graph._prepare_context("抖音消耗", None, "", "user-a")
    assert resolved.question == "抖音消耗"
    assert "只看抖音" in summary
    assert meta["memory_count"] == 1


def test_style_preference_is_captured_and_returned_every_turn():
    assert memory.extract_candidate("回答简短点") == "回答简短点"
    assert memory.infer_kind("回答简短点") == "preference"
    item = memory.remember_turn("user-a", "以后回答简短点，少列长段落")
    assert item is not None
    prompt = memory.preference_prompt("user-a")
    assert "回答简短点" in prompt
    # 普通事实/一次性问句不会混进偏好块
    memory.remember("user-a", "记住我们主要投抖音", kind="fact", importance=0.9)
    assert "主要投抖音" not in memory.preference_prompt("user-a")
    assert memory.preference_prompt("user-b") == ""
