from datetime import datetime

from app.core import nodes, scheduler
from app.core.actions import detect_action, parse_schedule


def test_parse_schedule_daily_and_chinese_time():
    assert parse_schedule("每天9点帮我生成昨日投放日报") == {
        "frequency": "daily",
        "time": "09:00",
        "weekday": 0,
    }
    assert parse_schedule("每个工作日早上九点半推送") == {
        "frequency": "weekdays",
        "time": "09:30",
        "weekday": 0,
    }


def test_parse_schedule_weekly():
    assert parse_schedule("每周五下午6点发上周渠道成本") == {
        "frequency": "weekly",
        "time": "18:00",
        "weekday": 4,
    }


def test_detect_task_cleans_question():
    action = detect_action("每天早上9点帮我生成昨日投放日报")
    assert action is not None and action.type == "create_task"
    assert action.question == "昨日投放日报"


def test_detect_task_pronoun_falls_back_to_last_turn():
    action = detect_action("每天9点把这个发给我")
    assert action is not None and action.type == "create_task"
    assert action.question == ""


def test_hourly_data_question_is_not_task():
    assert detect_action("每天各渠道的消耗") is None


def test_detect_skill_and_quoted_question():
    action = detect_action("把这个做成技能")
    assert action is not None and action.type == "create_skill"
    assert action.question == ""

    action = detect_action("把「上周各渠道消耗」做成技能")
    assert action is not None and action.question == "上周各渠道消耗"


def test_action_creates_task(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    result = nodes.action_node(
        {
            "question": "每天9点生成昨日投放日报",
            "action_type": "create_task",
            "action_question": "昨日投放日报",
            "action_frequency": "daily",
            "action_time": "09:00",
            "action_weekday": 0,
            "trace": [],
        }
    )
    assert "已创建定时任务" in result["report"]
    tasks = scheduler.load_tasks()
    assert tasks[0]["question"] == "昨日投放日报"
    assert tasks[0]["time"] == "09:00"


def test_action_creates_skill_confirmation(monkeypatch):
    monkeypatch.setattr(
        nodes,
        "_last_turn",
        lambda session_id, require_sql=True: {
            "question": "上周各渠道消耗",
            "sql": "SELECT 1",
            "answer": "上周消耗 100 万",
        },
    )
    monkeypatch.setattr(
        "app.skills.creator.create_skill_from_turn",
        lambda question, sql, report: {
            "name": "channel_cost",
            "title": "渠道成本",
            "description": "按渠道对比成本",
            "keywords": ["渠道", "对比"],
        },
    )
    result = nodes.action_node(
        {"action_type": "create_skill", "session_id": "s1", "trace": []}
    )
    assert "已生成技能" in result["report"]
    assert result["action_name"] == "channel_cost"


def test_weekly_next_run():
    now = datetime(2026, 12, 8, 10, 0, 0)  # 周二
    task = {"enabled": True, "time": "09:00", "frequency": "weekly", "weekday": 4}
    assert scheduler.compute_next_run(task, now) == "2026-12-11T09:00:00"

    task = {"enabled": True, "time": "09:00", "frequency": "weekly", "weekday": 1}
    assert scheduler.compute_next_run(task, now) == "2026-12-15T09:00:00"
