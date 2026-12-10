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
