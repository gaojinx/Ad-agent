"""后台/系统级 AI 调用计费测试：技能沉淀、知识学习、摘要压缩、显式技能生成、任务脚本生成。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.core import auth, credits, knowledge_learner, scheduler
from app.core import context as context_store
from app.core import llm as llm_module
from app.skills import creator as skill_creator
from app.skills import learner as skill_learner


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    credits.clear()
    yield
    auth.clear()
    credits.clear()
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    get_settings.cache_clear()


def _make_user(name: str, role: str = "user", credits_amount: float = 1.0):
    user = auth.create_user(name, "abc12345", role)
    if credits_amount:
        credits.grant(user.id, credits_amount, operator_id="boss", operator_name="boss")
    return user


def _fake_client(payload: str = "{}", usage: dict | None = None, model: dict | None = None):
    return SimpleNamespace(
        available=True,
        chat=lambda *_args, **_kwargs: payload,
        last_usage=usage or {"prompt_tokens": 600, "completion_tokens": 400, "total_tokens": 1_000},
        last_call_model=model or {"name": "后台模型", "model": "bg-model"},
    )


def test_skill_learner_bills_owner_and_skips_zero_balance(monkeypatch):
    user = _make_user("bg_skill_user", credits_amount=1.0)  # 10,000 tokens
    monkeypatch.setattr(skill_learner, "_auto_skill_count", lambda: 0)
    monkeypatch.setattr(skill_learner, "_last_run", 0.0)
    monkeypatch.setattr(skill_learner, "llm_client", _fake_client("{}"))

    skill_learner._learn("上周各渠道消耗怎么样", "报告内容", [{"消耗": 100}], user_id=user.id)
    assert credits.balance_info(user.id)["balance_tokens"] == 9_000
    log = credits.list_logs(user.id)[0]
    assert log["kind"] == "deduct"
    assert log["model"] == "后台模型"
    assert "后台自动沉淀技能" in log["note"]

    # 余额为 0 时跳过后台模型调用，不产生免费消耗
    empty = auth.create_user("bg_skill_empty", "abc12345", "user")
    calls = {"n": 0}

    def _chat(*_args, **_kwargs):
        calls["n"] += 1
        return "{}"

    client = _fake_client()
    client.chat = _chat
    monkeypatch.setattr(skill_learner, "llm_client", client)
    monkeypatch.setattr(skill_learner, "_last_run", 0.0)
    skill_learner._learn("另一个投放问题", "报告", [{"消耗": 1}], user_id=empty.id)
    assert calls["n"] == 0
    assert credits.list_logs(empty.id) == []


def test_knowledge_learner_bills_owner(monkeypatch, tmp_path):
    user = _make_user("bg_knowledge_user", credits_amount=1.0)
    monkeypatch.setattr(knowledge_learner, "KNOWLEDGE_DIR", tmp_path)
    monkeypatch.setattr(knowledge_learner, "PENDING_DIR", tmp_path)
    monkeypatch.setattr(knowledge_learner, "_auto_knowledge_count", lambda: 0)
    monkeypatch.setattr(knowledge_learner, "_last_run", 0.0)
    monkeypatch.setattr(knowledge_learner, "llm_client", _fake_client("{}"))

    knowledge_learner._learn(
        "抖音素材疲劳怎么判断", "报告内容" * 20, [{"ctr": 0.01}], user_id=user.id
    )
    assert credits.balance_info(user.id)["balance_tokens"] == 9_000
    log = credits.list_logs(user.id)[0]
    assert "后台自动沉淀行业知识" in log["note"]
    assert log["model"] == "后台模型"


def _context_with_turns(session_id: str, count: int = 8):
    from app.core.context import SessionContext, Turn

    context = SessionContext(session_id=session_id, title="测试会话", owner_id="")
    for index in range(1, count + 1):
        context.turns.append(
            Turn(
                seq=index,
                question=f"第{index}轮的问题",
                answer=f"第{index}轮的回答" * 5,
                created_at="2026-12-17T10:00:00",
            )
        )
    return context


def test_compact_context_bills_owner(monkeypatch):
    user = _make_user("bg_ctx_user", credits_amount=1.0)
    context = _context_with_turns("bg_ctx")
    context.owner_id = user.id
    context_store.clear_memory()
    context_store._memory_put("bg_ctx", context)
    client = _fake_client("旧轮次摘要：讨论了投放消耗")
    monkeypatch.setattr(context_store, "llm_client", client)

    assert context_store.compact_context("bg_ctx", keep=2, owner_id=user.id) is True
    assert credits.balance_info(user.id)["balance_tokens"] == 9_000
    log = credits.list_logs(user.id)[0]
    assert "后台会话摘要压缩" in log["note"]
    context_store.clear_memory()


def test_compact_context_low_balance_skips_model_call(monkeypatch):
    user = auth.create_user("bg_ctx_empty", "abc12345", "user")
    context = _context_with_turns("bg_ctx_empty")
    context_store.clear_memory()
    context_store._memory_put("bg_ctx_empty", context)
    calls = {"n": 0}

    def _chat(*_args, **_kwargs):
        calls["n"] += 1
        return "模型摘要"

    client = _fake_client()
    client.chat = _chat
    monkeypatch.setattr(context_store, "llm_client", client)
    assert context_store.compact_context("bg_ctx_empty", keep=2, owner_id=user.id) is True
    saved = context_store.load("bg_ctx_empty")
    assert saved is not None and saved.summary
    assert calls["n"] == 0
    context_store.clear_memory()


def test_explicit_skill_creation_bills_owner(monkeypatch):
    user = _make_user("bg_creator_user", credits_amount=1.0)
    monkeypatch.setattr(skill_creator, "llm_client", _fake_client("{}"))
    with pytest.raises(skill_creator.SkillCreateError):
        skill_creator.create_skill_from_turn(
            "上周各渠道消耗", "SELECT 1", "上周消耗 100 万", user_id=user.id
        )
    assert credits.balance_info(user.id)["balance_tokens"] == 9_000
    log = credits.list_logs(user.id)[0]
    assert "生成技能消耗" in log["note"]


def test_task_script_generation_bills_owner(monkeypatch):
    user = _make_user("bg_script_user", credits_amount=1.0)
    fake_llm = _fake_client("not-json")
    monkeypatch.setattr(llm_module, "llm_client", fake_llm)
    monkeypatch.setattr(scheduler, "_sample_source", lambda _task, _source: ([], ["列"]))

    with pytest.raises(ValueError):
        scheduler._generate_python_script(
            {"id": "task-bg", "name": "日报", "question": "昨天消耗怎么样"},
            {"sql": "SELECT 1", "columns": ["列"]},
            user_id=user.id,
        )
    assert credits.balance_info(user.id)["balance_tokens"] == 9_000
    log = credits.list_logs(user.id)[0]
    assert "定时任务脚本生成" in log["note"]
    assert log["model"] == "后台模型"


def test_connectivity_test_bills_super_admin(monkeypatch):
    from starlette.requests import Request

    from app import main as main_module

    admin = _make_user("bg_test_admin", role="super_admin", credits_amount=0)
    settings = get_settings()
    monkeypatch.setattr(type(settings), "llm_configured", property(lambda self: True))
    monkeypatch.setattr(settings, "llm_model", "test-model")
    client = _fake_client(
        "ok",
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        model={"name": "测试模型", "model": "test-model"},
    )
    monkeypatch.setattr(main_module, "llm_client", client)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/settings/test",
            "headers": [],
            "query_string": b"",
            "server": ("test", 80),
            "client": ("127.0.0.1", 1),
            "scheme": "http",
        }
    )
    request.state.user = admin

    result = main_module.test_settings(request, None)
    assert result["ok"] is True
    logs = credits.list_logs(admin.id)
    assert logs and logs[0]["kind"] == "deduct"
    assert logs[0]["delta_tokens"] == -120
    assert "模型连通性测试" in logs[0]["note"]
