"""定时任务 AI 故障修复：动作白名单、脚本修复与降级诊断。"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

from app.core import scheduler, task_repair
from app.core.llm import llm_client

VALID_SCRIPT = (
    "def run(ctx):\n"
    '    return {"report": "修复后的报告", "columns": ["a"], "rows": [{"a": 1}], '
    '"truncated": False, "date_start": ctx["start"], "date_end": ctx["end"]}\n'
)


def _sync_task() -> dict:
    return {
        "id": "t_sync",
        "name": "巨量每日同步",
        "question": "同步昨日巨量投放数据",
        "execution_mode": "sync",
        "last_status": "failed",
        "last_error": "数据同步失败：[WinError 10061] 由于目标计算机积极拒绝，无法连接。",
        "sync": {"source": "mock_oceanengine", "table_name": "ad_stat"},
        "owner_id": "",
    }


def test_repair_mock_sync_starts_service_and_retries(monkeypatch):
    task = _sync_task()
    calls: dict[str, str] = {}
    prompts: list[str] = []
    monkeypatch.setattr(scheduler, "get_task", lambda task_id: task if task_id == "t_sync" else None)
    monkeypatch.setattr(scheduler, "list_runs", lambda task_id, limit=6: [])
    monkeypatch.setattr(
        task_repair,
        "get_settings",
        lambda: SimpleNamespace(
            mock_oe_base_url="http://127.0.0.1:8021",
            mock_oe_token="demo-token",
            oceanengine_base_url="",
            oceanengine_access_token="",
            oceanengine_advertiser_id="",
        ),
    )
    monkeypatch.setattr(task_repair, "_endpoint_reachable", lambda base_url, timeout=1.2: False)

    def fake_ensure(base_url):
        calls["base_url"] = base_url
        return True, "已启动本地巨量模拟数据源服务"

    monkeypatch.setattr(task_repair, "_ensure_mock_service", fake_ensure)

    def fake_chat(system, user, **kwargs):
        prompts.append(user)
        return (
            '{"diagnosis": "本地巨量模拟数据源服务未启动", "action": "start_mock_service", '
            '"fix_summary": "启动服务并重试", "suggestion": "无需操作", "script_code": ""}'
        )

    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    monkeypatch.setattr(llm_client, "chat", fake_chat)

    def fake_execute(task_id, trigger="manual"):
        calls["trigger"] = trigger
        return {**task, "last_status": "success", "last_error": "", "last_report": "同步完成"}

    monkeypatch.setattr(scheduler, "execute_task", fake_execute)

    result = task_repair.repair_task("t_sync")
    assert result["fixed"] is True
    assert result["action"] == "start_mock_service"
    assert result["retried"] is True
    assert calls["base_url"] == "http://127.0.0.1:8021"
    assert calls["trigger"] == "ai_fix"
    assert result["task"]["last_status"] == "success"
    assert any("已启动本地巨量模拟数据源服务" in item for item in result["actions"])
    assert "WinError 10061" in prompts[0]
    assert '"unreachable": true' in prompts[0]


def test_repair_script_validates_saves_and_reruns(monkeypatch):
    task = {
        "id": "t_script",
        "name": "脚本日报",
        "question": "生成昨日投放日报",
        "execution_mode": "script",
        "last_status": "failed",
        "last_error": "脚本执行失败：division by zero",
        "script_status": "failed",
        "script": {"code": "def run(ctx):\n    return 1 / 0\n"},
        "owner_id": "",
    }
    monkeypatch.setattr(scheduler, "get_task", lambda task_id: task if task_id == "t_script" else None)
    monkeypatch.setattr(scheduler, "list_runs", lambda task_id, limit=6: [])
    monkeypatch.setattr(task_repair, "_endpoint_reachable", lambda base_url, timeout=1.2: True)
    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    monkeypatch.setattr(
        llm_client,
        "chat",
        lambda *args, **kwargs: json.dumps(
            {
                "diagnosis": "脚本发生除零错误",
                "action": "repair_script",
                "fix_summary": "补充除零保护",
                "suggestion": "无需操作",
                "script_code": VALID_SCRIPT,
            },
            ensure_ascii=False,
        ),
    )
    monkeypatch.setattr(
        scheduler,
        "_normalize_script",
        lambda script, task_id="": {"code": script.get("code", "")},
    )
    monkeypatch.setattr(scheduler, "_write_script_file", lambda task_id, code: None)
    state: dict = {}

    def fake_update(task_id, **fields):
        state.update(fields)
        return {**task, **fields}

    monkeypatch.setattr(scheduler, "_update_task", fake_update)
    monkeypatch.setattr(
        scheduler,
        "_execute_script",
        lambda task_obj, script: ("ok", ["a"], [{"a": 1}], False, date(2026, 12, 20), date(2026, 12, 20)),
    )

    def fake_execute(task_id, trigger="manual"):
        state["trigger"] = trigger
        return {**task, **state, "last_status": "success", "last_error": ""}

    monkeypatch.setattr(scheduler, "execute_task", fake_execute)
    result = task_repair.repair_task("t_script")
    assert result["fixed"] is True
    assert result["action"] == "repair_script"
    assert state["script_status"] == "ready"
    assert state["script_error"] == ""
    assert state["script"]["code"] == VALID_SCRIPT.strip()
    assert state["trigger"] == "ai_fix"


def test_permanent_error_never_auto_retries(monkeypatch):
    task = {
        "id": "t_credit",
        "name": "智能任务",
        "question": "日报",
        "execution_mode": "smart",
        "last_status": "failed",
        "last_error": "积分不足，请联系管理员",
        "owner_id": "",
    }
    monkeypatch.setattr(scheduler, "get_task", lambda task_id: task)
    monkeypatch.setattr(scheduler, "list_runs", lambda task_id, limit=6: [])
    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    monkeypatch.setattr(
        llm_client,
        "chat",
        lambda *args, **kwargs: '{"diagnosis":"积分不足","action":"retry_task","fix_summary":"","suggestion":"充值","script_code":""}',
    )
    called = {"retry": False}
    monkeypatch.setattr(
        scheduler,
        "execute_task",
        lambda *args, **kwargs: called.__setitem__("retry", True) or task,
    )
    result = task_repair.repair_task("t_credit")
    assert result["action"] == "manual"
    assert result["fixed"] is False
    assert result["retried"] is False
    assert called["retry"] is False


def test_ensure_mock_service_skips_running(monkeypatch):
    monkeypatch.setattr(task_repair, "_endpoint_reachable", lambda base_url, timeout=1.2: True)
    ok, message = task_repair._ensure_mock_service("http://127.0.0.1:8021")
    assert ok is True
    assert "已在运行" in message


def test_ensure_mock_service_rejects_remote_host(monkeypatch):
    monkeypatch.setattr(task_repair, "_endpoint_reachable", lambda base_url, timeout=1.2: False)
    ok, message = task_repair._ensure_mock_service("https://api.example.com/v1")
    assert ok is False
    assert "不是本机地址" in message
