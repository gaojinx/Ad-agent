from datetime import datetime

from app.core import nodes, scheduler
from app.core.actions import detect_action, parse_schedule, task_name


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


def test_create_task_question_and_name_do_not_keep_creation_leftover():
    action = detect_action("帮我创建一个定时任务，每天早上10点生成一个笑话")
    assert action is not None and action.type == "create_task"
    assert action.question == "生成一个笑话"
    assert task_name(action.question) == "笑话"

    action = detect_action("每天10点生成一段文案")
    assert action is not None and action.question == "生成一段文案"
    assert task_name(action.question) == "文案"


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

    # 「以后都/以后就…」指向既有套路：问题留空，沿用上一轮，不能把指令本身当查询
    for command in ("以后都按这个模板出日报", "以后就这样分析"):
        action = detect_action(command)
        assert action is not None and action.type == "create_skill"
        assert action.question == ""


def test_detect_task_commands_by_code_or_reference():
    run = detect_action("运行 T-8F3A2C")
    assert run is not None and run.type == "run_task"
    assert run.task_code == "8F3A2C"

    simple = detect_action("查看 #1")
    assert simple is not None and simple.type == "view_task"
    assert simple.task_code == "#1"

    disable = detect_action("停用这个任务", task_id="8f3a2c123456")
    assert disable is not None and disable.type == "disable_task"
    assert disable.task_id == "8f3a2c123456"

    view = detect_action("T-8F3A2C 下次几点跑")
    assert view is not None and view.type == "view_task"

    update = detect_action("改成每周五下午6点", task_id="8f3a2c123456")
    assert update is not None and update.type == "update_task"
    assert update.frequency == "weekly" and update.weekday == 4 and update.time == "18:00"


def test_task_code_does_not_hijack_data_question():
    assert detect_action("昨天各渠道消耗") is None
    assert detect_action("每天各渠道的消耗") is None
    assert detect_action("这个任务上周各渠道消耗", task_id="8f3a2c123456") is None
    assert detect_action("这个任务", task_id="8f3a2c123456").type == "view_task"


def test_task_action_disable_and_view(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    task = scheduler.upsert_task({"name": "日报", "question": "生成昨日投放日报"})
    code = scheduler.task_code(task)
    assert code == "#1"

    disabled = nodes.action_node(
        {"action_type": "disable_task", "action_task_id": task["id"], "trace": []}
    )
    assert "已停用" in disabled["report"]
    assert scheduler.get_task(task["id"])["enabled"] is False

    viewed = nodes.action_node(
        {"action_type": "view_task", "action_task_code": code, "trace": []}
    )
    assert code in viewed["report"]
    assert "停用" in viewed["report"]
    assert scheduler.find_task_by_code(code.lower())["id"] == task["id"]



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
    assert tasks[0]["name"] == "昨日投放日报"
    assert tasks[0]["time"] == "09:00"


def test_action_creates_content_task_with_clean_name(monkeypatch, tmp_path):
    monkeypatch.setattr(scheduler, "TASKS_FILE", tmp_path / "tasks.json")
    result = nodes.action_node(
        {
            "question": "帮我创建一个定时任务，每天早上10点生成一个笑话",
            "action_type": "create_task",
            "action_question": "生成一个笑话",
            "action_frequency": "daily",
            "action_time": "10:00",
            "action_weekday": 0,
            "trace": [],
        }
    )
    assert "已创建定时任务「笑话」" in result["report"]
    tasks = scheduler.load_tasks()
    assert tasks[0]["name"] == "笑话"
    assert tasks[0]["question"] == "生成一个笑话"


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


def test_detect_budget_review_intent():
    """预算建议类问句截进确定性模块（budget_advice），不再误入 NL2SQL。"""
    for question in ("预算建议", "最近哪些计划该加预算", "预算怎么调", "该不该给计划加预算"):
        action = detect_action(question)
        assert action is not None and action.type == "budget_review", question
    # 普通取数问题不误伤
    for question in ("昨天抖音消耗多少", "预算超支的计划消耗", "上月各渠道线索量"):
        action = detect_action(question)
        assert action is None or action.type not in {"budget_review", "material_health"}, question


def test_detect_material_health_intent():
    """素材健康类问句截进确定性模块（material_lifecycle），不再误入 NL2SQL。"""
    for question in ("有没有素材该换了", "素材疲劳", "素材健康度", "哪些素材要换新", "素材什么时候该换"):
        action = detect_action(question)
        assert action is not None and action.type == "material_health", question
    for question in ("素材分析", "看下素材视频", "3月创意消耗排行"):
        action = detect_action(question)
        assert action is None or action.type not in {"budget_review", "material_health"}, question
