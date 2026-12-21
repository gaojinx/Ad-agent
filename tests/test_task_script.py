from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from app.core import scheduler

SAFE_CODE = """def run(ctx):
    return {
        "report": "**回答**\\n\\n脚本执行成功。",
        "columns": ["a"],
        "rows": [{"a": 1}],
        "date_start": ctx["start"],
        "date_end": ctx["end"],
    }
"""


def _task(**extra: Any) -> dict[str, Any]:
    task = {
        "id": "task-1",
        "code": "#1",
        "name": "日报",
        "question": "生成昨日投放日报",
        "frequency": "daily",
        "time": "09:00",
        "enabled": True,
        "execution_mode": "script",
        "script_status": "ready",
        "script": {
            "version": 2,
            "language": "python",
            "code": SAFE_CODE,
            "date_rule": "question",
            "columns": ["a"],
        },
    }
    task.update(extra)
    return task


def test_question_change_invalidates_script_and_last_sql() -> None:
    existing = _task(last_sql="SELECT 1", last_columns=["a"], script_status="ready")
    updated = scheduler.normalize_task(
        {
            "name": existing["name"],
            "question": "生成上周投放日报",
            "frequency": "daily",
            "time": "09:00",
            "enabled": True,
        },
        existing,
    )
    assert updated["execution_mode"] == "smart"
    assert updated["script"] is None
    assert updated["script_status"] == ""
    assert updated["last_sql"] == ""
    assert updated["last_columns"] == []


def test_question_unchanged_keeps_script() -> None:
    existing = _task(last_sql="SELECT 1", last_columns=["a"], script_status="ready")
    updated = scheduler.normalize_task(
        {
            "name": existing["name"],
            "question": existing["question"],
            "frequency": "daily",
            "time": "09:00",
            "enabled": True,
        },
        existing,
    )
    assert updated["execution_mode"] == "script"
    assert updated["script"] is not None
    assert updated["script"]["language"] == "python"
    assert updated["last_sql"] == "SELECT 1"


def test_normalize_script_loads_generated_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(scheduler, "TASK_SCRIPTS_DIR", tmp_path)
    scheduler._write_script_file("task-1", SAFE_CODE)
    script = scheduler._normalize_script({}, task_id="task-1")
    assert script is not None
    assert script["code"] == SAFE_CODE.strip()
    assert script["file"] == "config/task_scripts/task-1.py"


def test_validate_python_code_rejects_import() -> None:
    with pytest.raises(ValueError, match="不允许使用 Import"):
        scheduler._validate_python_code("def run(ctx):\n    import os\n    return {}\n")


def test_validate_python_code_rejects_open_and_dunder() -> None:
    with pytest.raises(ValueError, match="open"):
        scheduler._validate_python_code("def run(ctx):\n    open('x')\n    return {}\n")
    with pytest.raises(ValueError, match="不允许访问属性 __globals__"):
        scheduler._validate_python_code("def run(ctx):\n    return ctx['query'].__globals__\n")


def test_execute_python_script_returns_report(monkeypatch) -> None:
    task = _task()
    monkeypatch.setattr(scheduler, "_latest_stat_date", lambda: date(2026, 12, 8))
    report, columns, rows, truncated, start, end = scheduler._execute_script(task, task["script"])
    assert "脚本执行成功" in report
    assert columns == ["a"]
    assert rows == [{"a": 1}]
    assert truncated is False
    assert start == date(2026, 12, 8)
    assert end == date(2026, 12, 8)


def test_execute_python_script_rejects_unsafe_code(monkeypatch) -> None:
    task = _task()
    script = {
        **task["script"],
        "code": "def run(ctx):\n    import os\n    return {'report': 'x'}\n",
    }
    with pytest.raises(ValueError, match="不允许使用 Import"):
        scheduler._execute_script(task, script)


DATA_ONLY_CODE = (
    "def run(ctx):\n"
    '    return {"columns": ["a"], "rows": [{"a": 1}], '
    '"date_start": ctx["start"], "date_end": ctx["end"]}\n'
)


def test_execute_python_script_accepts_rows_without_report(monkeypatch) -> None:
    """新契约：脚本只输出 rows/columns 即可，不强制写 report（分析交给 AI）。"""
    task = _task()
    script = {**task["script"], "code": DATA_ONLY_CODE}
    monkeypatch.setattr(scheduler, "_latest_stat_date", lambda: date(2026, 12, 8))
    report, columns, rows, truncated, start, end = scheduler._execute_script(task, script)
    assert report == ""
    assert columns == ["a"]
    assert rows == [{"a": 1}]
    assert truncated is False
    assert start == end == date(2026, 12, 8)


def test_execute_python_script_runs_script_file_first(tmp_path, monkeypatch) -> None:
    """脚本通道以落盘脚本文件为准：文件存在时优先执行文件而不是任务配置里的旧 code。"""
    monkeypatch.setattr(scheduler, "TASK_SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr(scheduler, "_latest_stat_date", lambda: date(2026, 12, 8))
    scheduler._write_script_file("task-1", DATA_ONLY_CODE.replace('"a": 1', '"a": 2'))
    task = _task()
    script = {**task["script"], "code": DATA_ONLY_CODE}
    _report, _columns, rows, *_rest = scheduler._execute_script(task, script)
    assert rows == [{"a": 2}]


def test_execute_locked_script_channel_uses_ai_only_for_analysis(monkeypatch) -> None:
    """脚本通道：执行脚本取数后只调用 AI 分析，不回到 Agent 链路重新生成 SQL。"""
    task = _task()
    task["script"] = {**task["script"], "code": DATA_ONLY_CODE}
    updates: list[dict[str, Any]] = []
    analysis_calls: list[tuple[Any, ...]] = []

    def fake_update(_task_id: str, **fields: Any) -> dict[str, Any]:
        updates.append(fields)
        return {**task, **fields}

    def fake_analysis(task_obj, script_obj, rows, columns, start, end, truncated=False, user_id=""):
        analysis_calls.append((columns, rows, start, end))
        return "## 结论\n\nAI 分析报告"

    monkeypatch.setattr(scheduler, "get_task", lambda _task_id: dict(task))
    monkeypatch.setattr(scheduler, "_update_task", fake_update)
    monkeypatch.setattr(scheduler, "_latest_stat_date", lambda: date(2026, 12, 8))
    monkeypatch.setattr(scheduler, "_analyze_script_output", fake_analysis)
    monkeypatch.setattr(scheduler, "_record_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)

    import app.core.graph as graph

    def fail_agent(*_args, **_kwargs):
        raise AssertionError("脚本通道不应回退 Agent 链路")

    monkeypatch.setattr(graph, "run_agent", fail_agent)

    updated = scheduler._execute_locked("task-1")

    assert updated is not None
    assert updated["last_status"] == "success"
    assert updated["last_execution"] == "script"
    assert updated["last_report"] == "## 结论\n\nAI 分析报告"
    assert updated["last_columns"] == ["a"]
    assert analysis_calls and analysis_calls[0][0] == ["a"]
    assert analysis_calls[0][1] == [{"a": 1}]


def test_generate_script_prompt_is_data_only_and_carries_retry_error(monkeypatch) -> None:
    from app.core.llm import llm_client

    prompts: list[str] = []

    def fake_chat(system: str, user: str, **kwargs: Any) -> str:
        prompts.append(user)
        return (
            '{"code": "def run(ctx):\\n    return {\\"columns\\": [\\"a\\"], \\"rows\\": []}\\n", '
            '"columns": ["a"]}'
        )

    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    monkeypatch.setattr(llm_client, "chat", fake_chat)
    monkeypatch.setattr(scheduler, "_latest_stat_date", lambda: date(2026, 12, 8))
    task = _task(question="生成昨日投放日报")
    script = scheduler._generate_python_script(
        task,
        {"sql": "SELECT 1 AS a", "columns": ["a"], "rows": [{"a": 1}]},
        user_id="",
        previous_code="def run(ctx):\n    return open('x')",
        previous_error="脚本不允许调用 open",
    )
    assert script["code"].startswith("def run(ctx):")
    assert "不要生成 report" in prompts[0]
    assert "上一次生成的脚本实跑校验失败：脚本不允许调用 open" in prompts[0]
    assert "复用它" in prompts[0]


def test_execute_locked_falls_back_to_agent_when_script_fails(monkeypatch) -> None:
    task = _task()
    updates: list[dict[str, Any]] = []

    def fake_update(_task_id: str, **fields: Any) -> dict[str, Any]:
        updates.append(fields)
        return {**task, **fields}

    monkeypatch.setattr(scheduler, "get_task", lambda _task_id: dict(task))
    monkeypatch.setattr(scheduler, "_update_task", fake_update)
    monkeypatch.setattr(
        scheduler,
        "_execute_script",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(scheduler, "_record_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)

    import app.core.graph as graph

    monkeypatch.setattr(
        graph,
        "run_agent",
        lambda _question, **_kwargs: {
            "report": "回退报告",
            "sql": "SELECT 1",
            "columns": ["a"],
            "date_start": "2026-12-08",
            "date_end": "2026-12-08",
        },
    )

    updated = scheduler._execute_locked("task-1")

    assert updated is not None
    assert updated["last_status"] == "success"
    assert updated["last_execution"] == "script_fallback"
    assert updated["last_report"] == "回退报告"
    assert any(item.get("script_status") == "failed" for item in updates)
