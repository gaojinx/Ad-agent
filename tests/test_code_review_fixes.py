"""全库 review 修复的回归测试：任务归属/回收站、管理接口权限、登录枚举与 IM 校验。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import audit as audit_module
from app.core import auth, im_bot, nodes, scheduler
from app.core import auth as auth_store
from app.main import app, empty_task_trash, purge_task, restore_task


def _user(uid: str, role: str = "user", org_id: str = "default") -> auth.User:
    return auth.User(
        id=uid,
        username=uid,
        role=role,
        status="active",
        token_version=1,
        org_id=org_id,
    )


def test_duplicate_task_is_scoped_by_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    first = scheduler.upsert_task(
        {"name": "昨日日报", "question": "昨日消耗", "owner_id": "alice"}
    )
    second = scheduler.upsert_task(
        {"name": "昨日日报", "question": "昨日消耗", "owner_id": "bob"}
    )
    assert first["id"] != second["id"]
    assert second["owner_id"] == "bob"
    assert not second.get("_duplicate")


def test_chat_task_actions_stay_in_owner_scope(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    alice_task = scheduler.upsert_task(
        {"name": "爱丽丝日报", "question": "爱丽丝专属问题", "owner_id": "alice", "enabled": True}
    )
    created = nodes.action_node(
        {
            "question": "每天9点生成昨日投放日报",
            "action_type": "create_task",
            "action_question": "昨日投放日报",
            "action_frequency": "daily",
            "action_time": "09:00",
            "action_weekday": 0,
            "user_id": "bob",
            "trace": [],
        }
    )
    assert "已创建定时任务" in created["report"]
    bob_tasks = [item for item in scheduler.load_tasks() if item.get("owner_id") == "bob"]
    assert len(bob_tasks) == 1
    assert bob_tasks[0]["question"] == "昨日投放日报"

    denied = nodes.action_node(
        {
            "action_type": "disable_task",
            "action_task_id": alice_task["id"],
            "user_id": "bob",
            "trace": [],
        }
    )
    assert "没找到任务" in denied["report"]
    assert scheduler.get_task(alice_task["id"])["enabled"] is True

    code = scheduler.task_code(alice_task)
    denied_by_code = nodes.action_node(
        {"action_type": "view_task", "action_task_code": code, "user_id": "bob", "trace": []}
    )
    assert "没找到任务" in denied_by_code["report"]
    assert "最近一次报告" not in denied_by_code["report"]


def test_task_trash_restore_purge_and_empty_are_scoped(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    users = [
        _user("admin-a", "admin", "org-a"),
        _user("alice", "user", "org-a"),
        _user("admin-b", "admin", "org-b"),
        _user("bob", "user", "org-b"),
    ]
    monkeypatch.setattr(auth_store, "list_users", lambda: users)
    # 任务归属判断的助手已下沉到 app/api_common，补丁目标随之移动
    monkeypatch.setattr("app.api_common.get_settings", lambda: SimpleNamespace(auth_enabled=True))
    monkeypatch.setattr("app.main.get_settings", lambda: SimpleNamespace(auth_enabled=True))
    admin_a = users[0]
    admin_b = users[2]

    alice_task = scheduler.upsert_task(
        {"name": "A任务", "question": "问A", "owner_id": "alice"}
    )
    bob_task = scheduler.upsert_task(
        {"name": "B任务", "question": "问B", "owner_id": "bob"}
    )
    assert scheduler.delete_task(alice_task["id"])
    assert scheduler.delete_task(bob_task["id"])

    # 跨组织恢复不能生效（之前会先恢复再报 404）
    with pytest.raises(HTTPException) as exc:
        restore_task(bob_task["id"], user=admin_a)
    assert exc.value.status_code == 404
    assert scheduler.get_trashed_task(bob_task["id"]) is not None

    restored = restore_task(alice_task["id"], user=admin_a)
    assert restored["id"] == alice_task["id"]
    assert scheduler.get_trashed_task(alice_task["id"]) is None

    # 彻底删除回收站任务：之前 get_task 不包含回收站记录导致永远 404
    assert scheduler.delete_task(alice_task["id"])
    assert purge_task(alice_task["id"], user=admin_a) == {"ok": True}
    assert scheduler.get_trashed_task(alice_task["id"]) is None

    # 清空回收站：org-a 的管理员不能清掉 org-b 的任务
    carol_task = scheduler.upsert_task(
        {"name": "A2任务", "question": "问A2", "owner_id": "alice"}
    )
    assert scheduler.delete_task(carol_task["id"])
    cleared = empty_task_trash(user=admin_a)
    assert cleared["removed"] == 1
    assert scheduler.get_trashed_task(carol_task["id"]) is None
    assert scheduler.get_trashed_task(bob_task["id"]) is not None
    # org-b 管理员仍可清理自己的
    assert empty_task_trash(user=admin_b)["removed"] == 1


def test_disabled_account_does_not_leak_without_password(monkeypatch):
    monkeypatch.setattr(auth.get_settings(), "auth_enabled", False)
    user = auth.create_user("locked_user", "abc12345", "user")
    auth.update_user(user.id, status="disabled")

    captcha = auth.create_captcha()
    with pytest.raises(ValueError, match="用户名或密码不正确"):
        auth.login_with_first(
            "locked_user",
            "wrong-pass",
            captcha["captcha_id"],
            auth._captchas[captcha["captcha_id"]]["code"],
        )
    captcha = auth.create_captcha()
    with pytest.raises(ValueError, match="账号已停用"):
        auth.login_with_first(
            "locked_user",
            "abc12345",
            captcha["captcha_id"],
            auth._captchas[captcha["captcha_id"]]["code"],
        )


def test_im_bot_fails_closed_without_verify_token(monkeypatch):
    settings = SimpleNamespace(
        im_bot_enabled=True,
        im_bot_verify_token="",
        im_bot_reply_webhook="",
        im_bot_allowed_users="",
        im_bot_account_username="",
        auth_enabled=False,
        reply_timeout_sec=30,
    )
    monkeypatch.setattr(im_bot, "get_settings", lambda: settings)
    with pytest.raises(im_bot.ImBotError, match="未配置"):
        im_bot.handle_event("generic", {"question": "hi", "user_id": "u1"})


def test_admin_only_management_endpoints_reject_normal_user(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    try:
        auth.create_user("review_boss", "abc12345", "super_admin")
        auth.create_user("review_member", "abc12345", "user")
        client = TestClient(app)

        def _token(username: str) -> dict[str, str]:
            captcha = client.get("/auth/captcha").json()
            code = auth._captchas[captcha["captcha_id"]]["code"]
            resp = client.post(
                "/auth/login",
                json={
                    "username": username,
                    "password": "abc12345",
                    "captcha_id": captcha["captcha_id"],
                    "captcha_code": code,
                },
            )
            assert resp.status_code == 200, resp.text
            return {"X-Auth-Token": resp.json()["token"]}

        member_headers = _token("review_member")
        boss_headers = _token("review_boss")
        assert client.get("/feedback/stats", headers=member_headers).status_code == 403
        assert client.get("/feedback/records", headers=member_headers).status_code == 403
        assert client.get("/feedback/quality", headers=member_headers).status_code == 403
        assert client.get("/eval/summary", headers=member_headers).status_code == 403
        assert client.get("/skills/trash", headers=member_headers).status_code == 403
        assert (
            client.delete(
                "/feedback/records", params={"rating": "bad"}, headers=member_headers
            ).status_code
            == 403
        )
        assert client.get("/skills/trash", headers=boss_headers).status_code == 200
    finally:
        auth.clear()
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
        get_settings.cache_clear()


# ---------- 第二轮 review 修复回归 ----------


def test_task_payload_accepts_weekly_and_weekday():
    from app.main import ScheduledTaskPayload

    payload = ScheduledTaskPayload(
        name="周报", question="上周消耗", frequency="weekly", weekday=2
    )
    assert payload.frequency == "weekly"
    assert payload.weekday == 2


def test_task_api_weekly_create_and_sync_preserved_on_update(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    client = TestClient(app)
    headers = {"X-User-Id": "dev-review"}
    created = client.post(
        "/tasks",
        headers=headers,
        json={
            "name": "每周复盘",
            "question": "上周消耗",
            "frequency": "weekly",
            "weekday": 2,
            "time": "09:00",
            "enabled": True,
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["frequency"] == "weekly"
    assert created.json()["weekday"] == 2

    sync_task = scheduler.upsert_task(
        {
            "name": "同步任务",
            "question": "同步数据",
            "execution_mode": "sync",
            "sync": {"source": "mock_oceanengine", "table_name": "imp_review"},
            "owner_id": "dev-review",
        }
    )
    # 前端 toggle 只显式传基础字段（不传 sync）：旧值必须保留，不能被默认 None 清空
    toggled = client.put(
        f"/tasks/{sync_task['id']}",
        headers=headers,
        json={
            "name": sync_task["name"],
            "question": sync_task["question"],
            "frequency": "daily",
            "weekday": 0,
            "time": "09:00",
            "enabled": False,
        },
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["execution_mode"] == "sync"
    assert toggled.json()["sync"]["source"] == "mock_oceanengine"


def test_script_channel_allowed_in_single_machine_mode():
    client = TestClient(app)
    # 单机模式无账号体系豁免：不存在的任务应返回 404 而不是 403
    resp = client.post("/tasks/no-such-task/script")
    assert resp.status_code == 404


def test_single_machine_current_user_matches_device_id():
    from app.main import current_user

    class _Req:
        headers = {"X-User-Id": "device-abc"}

    user = current_user(_Req())
    assert user.id == "device-abc"
    assert auth.is_admin_role(user.role)


def test_user_cache_preserves_token_version_zero():
    user = auth.User(
        id="u_cache_tv0", username="tv0", role="user", status="active", token_version=0
    )
    cached = auth._user_to_cache(user)
    restored = auth._user_from_cache(cached)
    assert restored is not None
    assert restored.token_version == 0


def test_llm_client_usage_isolated_per_thread():
    import threading

    from app.core.llm import LLMClient

    client = LLMClient()
    results: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def worker(name: str, tokens: int) -> None:
        client.last_usage = {"prompt_tokens": tokens, "completion_tokens": 0, "total_tokens": tokens}
        client.last_call_model = {"name": name}
        barrier.wait()
        barrier.wait()
        results[name] = client.last_usage["total_tokens"]

    threads = [
        threading.Thread(target=worker, args=("a", 11)),
        threading.Thread(target=worker, args=("b", 22)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == {"a": 11, "b": 22}


def test_action_node_admin_actions_require_admin(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    try:
        member = auth.User(id="u_member", username="m", role="user", status="active")
        monkeypatch.setattr(auth, "get_user", lambda uid: member if uid == "u_member" else None)
        denied = nodes.action_node(
            {
                "action_type": "set_target",
                "action_params": {"metric": "cpl", "op": "lte", "value": 80},
                "user_id": "u_member",
                "trace": [],
            }
        )
        assert "仅管理员" in denied["report"]
    finally:
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
        get_settings.cache_clear()


def test_stream_session_finish_cancels_timeout_timer():
    import threading

    from app.core.stream_sessions import StreamRegistry

    release = threading.Event()

    def producer(_session):
        release.wait(5)
        yield {"type": "done"}

    registry = StreamRegistry()
    session = registry.get_or_start("timer-check", "fp", producer, timeout_sec=300)
    try:
        assert session._timer is not None
        session.finish()
        assert session._timer is None
    finally:
        release.set()


def test_list_sessions_owner_ids_does_not_crash(monkeypatch):
    from app.core import context as context_store

    captured: list[tuple[object, dict]] = []

    class _Result:
        def mappings(self):
            return self

        def all(self):
            return []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params):
            captured.append((statement, params))
            return _Result()

    class _Engine:
        def connect(self):
            return _Conn()

    monkeypatch.setattr(context_store, "_session_meta_ready", True)
    monkeypatch.setattr(context_store, "ensure_session_owner_column", lambda: True)
    monkeypatch.setattr(context_store, "_ro_engine", lambda: _Engine())
    rows = context_store.list_sessions(limit=10, owner_ids={"u1", "u2"})
    assert rows == []
    assert captured


def test_secret_generation_persists_single_file(monkeypatch, tmp_path):
    """并发首次启动只能落一份密钥（O_EXCL + 锁），不能各生成一份互相判签无效。"""
    target = tmp_path / ".auth_secret"
    monkeypatch.setattr(auth, "_SECRET", None)
    monkeypatch.setattr(auth, "_SECRET_FILE", target)
    monkeypatch.setattr(auth.get_settings(), "auth_secret", "")
    first = auth._secret()
    assert first
    assert target.exists() and target.read_text(encoding="utf-8").strip() == first
    monkeypatch.setattr(auth, "_SECRET", None)
    assert auth._secret() == first  # 重新读回同一份


def test_secret_generation_repairs_empty_file(monkeypatch, tmp_path):
    """空/损坏的密钥文件应被修复并持久化，重启后不能每次换新密钥导致登录态失效。"""
    target = tmp_path / ".auth_secret"
    target.write_text("", encoding="utf-8")
    monkeypatch.setattr(auth, "_SECRET", None)
    monkeypatch.setattr(auth, "_SECRET_FILE", target)
    monkeypatch.setattr(auth.get_settings(), "auth_secret", "")
    first = auth._secret()
    assert first
    assert target.read_text(encoding="utf-8").strip() == first
    monkeypatch.setattr(auth, "_SECRET", None)
    assert auth._secret() == first


def test_captcha_getdel_consumed_atomically(monkeypatch):
    """Redis 验证码消费优先使用 GETDEL（一次取出即作废）。"""
    from app.core import shared_state, stream_sessions  # noqa: F401

    calls = []

    class _Redis:
        def __init__(self):
            self.store = {}

        def set(self, key, value, ex=None):
            self.store[key] = value

        def getdel(self, key):
            calls.append(key)
            return self.store.pop(key, None)

        def delete(self, key):
            self.store.pop(key, None)

    client = _Redis()
    shared_state.reset_for_tests(client)
    try:
        captcha = auth.create_captcha()
        cid = captcha["captcha_id"]
        raw = client.store[f"ad:captcha:{cid}"]
        import json as _json

        code = _json.loads(raw)["code"]
        assert auth.verify_captcha(cid, code) is True
        assert auth.verify_captcha(cid, code) is False
        assert any(key.startswith("ad:captcha:") for key in calls)
    finally:
        shared_state.reset_for_tests(None, initialized=True)


def test_ratelimit_redis_uses_pipeline(monkeypatch):
    """Redis 限流用管道同时 INCR+EXPIRE，避免中途退出留下永不过期键。"""
    from app.core import shared_state
    from app.core.ratelimit import RateLimiter

    ops = []

    class _Pipe:
        def incr(self, key):
            ops.append(("incr", key))

        def expire(self, key, ttl):
            ops.append(("expire", key, ttl))

        def execute(self):
            return [1, True]

    class _Redis:
        def pipeline(self):
            return _Pipe()

    shared_state.reset_for_tests(_Redis())
    try:
        limiter = RateLimiter()
        allowed, _ = limiter.hit("pipe:key", 5)
        assert allowed is True
        assert [op[0] for op in ops] == ["incr", "expire"]
    finally:
        shared_state.reset_for_tests(None, initialized=True)


def test_examples_endpoint_returns_items():
    client = TestClient(app)
    resp = client.get("/examples")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert items and all("question" in item for item in items)


# ---------- 第三轮 review 修复回归 ----------


def test_execute_task_no_self_deadlock_on_duplicate_run(monkeypatch, tmp_path):
    """同一任务并发触发第二次 execute_task 时不能自死锁（_LOCK 内调 get_task）。"""
    import threading
    import time as _time

    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(scheduler, "RUNS_FILE", tmp_path / "runs.json")
    task = scheduler.upsert_task({"name": "死锁检查", "question": "昨日消耗", "owner_id": "u1"})
    release = threading.Event()
    original = scheduler._execute_locked

    def slow_execute(task_id, trigger="manual", sync_range=None):
        release.wait(5)
        return original(task_id, trigger, sync_range=sync_range)

    monkeypatch.setattr(scheduler, "_execute_locked", slow_execute)
    first = threading.Thread(target=lambda: scheduler.execute_task(task["id"]))
    first.start()
    _time.sleep(0.2)  # 让第一次进入运行中
    result: list = []

    def second():
        result.append(scheduler.execute_task(task["id"]))

    second_thread = threading.Thread(target=second)
    second_thread.start()
    second_thread.join(5)
    try:
        assert not second_thread.is_alive(), "第二次 execute_task 卡死（自死锁）"
    finally:
        release.set()
        first.join(5)


def test_secret_file_lock_released(monkeypatch, tmp_path):
    """密钥生成后锁文件必须清理，且重读得到同一份密钥。"""
    monkeypatch.setattr(auth, "_SECRET", None)
    monkeypatch.setattr(auth, "_SECRET_FILE", tmp_path / ".auth_secret")
    monkeypatch.setattr(auth.get_settings(), "auth_secret", "")
    value = auth._secret()
    assert value
    assert (tmp_path / ".auth_secret").read_text(encoding="utf-8").strip() == value
    assert not (tmp_path / ".auth_secret.lock").exists()
    monkeypatch.setattr(auth, "_SECRET", None)
    assert auth._secret() == value


def test_audit_detail_json_never_invalid():
    import json as _json

    nasty = {
        "summary": "很长的摘要" * 400 + ('\t\n"quotes"\\' * 40),
        "titles": ["标题" * 120] * 6,
        "status": "failed",
    }
    out = audit_module._detail_json(nasty)
    assert out is not None and len(out) <= audit_module._MAX_DETAIL_CHARS
    _json.loads(out)  # 必须仍是合法 JSON


def test_queue_item_keeps_conversation_id():
    from app.core import live_chat

    cleaned = live_chat._clean_queue_item(
        {"id": "q1", "text": "继续", "conversationId": "conv-abc"}
    )
    assert cleaned is not None
    assert cleaned.get("conversationId") == "conv-abc"
