"""对话式目标 / 巡检规则指令解析与执行（P1-1）。"""

import datetime as dt

import pytest

from app.core import metric_alerts, nodes, targets
from app.core.actions import detect_action


def test_detect_target_command_basic():
    action = detect_action("本月线索成本目标不超过 80")
    assert action is not None and action.type == "set_target"
    assert action.metric == "cpl"
    assert action.op == "lte"
    assert action.value == 80.0
    assert action.period_type == "monthly"
    assert action.scope_type == "all"


def test_detect_target_command_channel_and_default_op():
    action = detect_action("把本周抖音 ROI 目标改成 2")
    assert action is not None and action.type == "set_target"
    assert action.metric == "roi"
    assert action.op == "gte"
    assert action.value == 2.0
    assert action.period_type == "weekly"
    assert action.scope_type == "channel" and action.scope_value == "douyin"


def test_detect_target_command_percent_and_custom_range():
    year = dt.date.today().year
    action = detect_action("设置 12月1日到12月31日 点击率目标不低于 2%")
    assert action is not None and action.type == "set_target"
    assert action.metric == "ctr"
    assert action.op == "gte"
    assert action.value == pytest.approx(0.02)
    assert action.period_type == "custom"
    assert action.start_date == f"{year}-12-01"
    assert action.end_date == f"{year}-12-31"


def test_detect_target_command_quoted_plan_scope():
    action = detect_action("这个月计划「抖音-计划3」的线索成本目标控制在 60 元")
    assert action is not None and action.type == "set_target"
    assert action.metric == "cpl"
    assert action.op == "lte"
    assert action.value == 60.0
    assert action.scope_type == "plan" and action.scope_value == "抖音-计划3"


def test_target_question_is_not_command():
    assert detect_action("本月线索成本目标完成得怎么样？") is None
    assert detect_action("本月线索成本目标是多少") is None
    assert detect_action("如何设置线索成本目标 80") is None


def test_detect_alert_rule_command():
    action = detect_action("加一条预警：线索成本连续 3 天超过 120")
    assert action is not None and action.type == "create_alert_rule"
    assert action.metric == "cpl"
    assert action.op == "gt"
    assert action.value == 120.0
    assert action.consecutive == 3
    assert action.scope_type == "all"

    remind = detect_action("抖音 ROI 低于 1.2 连续 2 天提醒我")
    assert remind is not None and remind.type == "create_alert_rule"
    assert remind.metric == "roi"
    assert remind.op == "lt"
    assert remind.value == pytest.approx(1.2)
    assert remind.consecutive == 2
    assert remind.scope_type == "channel" and remind.scope_value == "douyin"


def test_alert_rule_question_is_not_command():
    assert detect_action("线索成本超过 120 的预警怎么设置？") is None
    assert detect_action("每天提醒我线索成本高于 100") is not None
    # 没带“连续 N 天”的每日提醒仍走定时任务，不误判为巡检规则
    assert detect_action("每天提醒我线索成本高于 100").type == "create_task"


def test_anomaly_followup_question_is_not_create_alert_rule():
    """异常提醒追问（追踪码 139e2787）：带“阈值/超过”的分析问句不能误建巡检规则。"""
    questions = (
        "「春季新品爆量计划」的点击率为 1.46%，超过阈值 1.50%（1.0x），"
        "请分析原因，并给出具体的修复建议和投放决策",
        "「抖音-线索-03」的线索成本为 386.60元，超过阈值 120.00元（3.2x），"
        "请分析原因，并给出具体的修复建议和投放决策",
        "「春季新品爆量计划」的投产比低于阈值 1.20（1.0x），请分析原因并给出投放决策",
        "昨天点击率超过阈值的有几个",
    )
    for question in questions:
        assert detect_action(question) is None
    # 进入意图节点后应走投放分析链路，而不是 action 节点
    result = nodes.intent_node({"question": questions[0], "original_question": questions[0], "trace": []})
    assert result["intent"] == "in_scope"
    assert "action_type" not in result

    # 明确指令仍能正常创建规则
    for command in (
        "帮我添加一条预警：点击率连续 2 天低于 1.5%",
        "线索成本连续 3 天超过 120 就预警",
        "新增巡检规则：抖音 ROI 低于 1.2 连续 2 天",
    ):
        action = detect_action(command)
        assert action is not None and action.type == "create_alert_rule"


def test_analysis_statement_does_not_trigger_write_actions():
    """同类问题统一收口：数据陈述 / 复盘 / 进度询问句不能触发目标或规则写操作。"""
    for question in (
        # 目标复盘 / 进度询问
        "本月线索成本目标不超过 80，已连续 3 天超标，请分析原因",
        "本月线索成本目标不超过 80，现在达成情况",
        "线索成本目标不超过 80，但线索成本 105，帮我分析下原因",
        "投放目标设成线索成本不超过100，这周达标了吗",
        "上个月线索成本目标是 80，现在涨到 120 了",
        # 带“取消/删除”字样的复盘叙述
        "取消线索成本目标后线索成本反而涨了，分析原因",
        "把预算从 5000 调整到 8000 后消耗反而下降，分析原因",
        # 带时间词的追问不能被当成创建定时任务
        "删除线索成本预警后为什么还是每天提醒",
    ):
        assert detect_action(question) is None, question

    # 合法写指令不受影响
    assert detect_action("本月线索成本目标不超过 80").type == "set_target"
    assert detect_action("把线索成本目标删掉").type == "delete_target"
    assert detect_action("删除线索成本预警").type == "delete_alert_rule"


def test_action_node_set_target_create_then_update(monkeypatch):
    monkeypatch.setattr(targets, "ensure_schema", lambda: False)
    targets.reset_memory_for_tests()
    params = {
        "metric": "cpl",
        "op": "lte",
        "value": 80,
        "period_type": "monthly",
        "start_date": "",
        "end_date": "",
        "scope_type": "all",
        "scope_value": "",
        "consecutive": 0,
    }
    created = nodes.action_node(
        {"action_type": "set_target", "action_params": params, "trace": []}
    )
    assert "已设定目标" in created["report"]
    assert "线索成本" in created["report"]
    rows = targets.list_targets()
    assert len(rows) == 1 and rows[0]["target_value"] == 80.0

    updated = nodes.action_node(
        {
            "action_type": "set_target",
            "action_params": {**params, "value": 90},
            "trace": [],
        }
    )
    assert "已更新目标" in updated["report"]
    rows = targets.list_targets()
    assert len(rows) == 1 and rows[0]["target_value"] == 90.0
    assert "90" in rows[0]["name"]  # 自动名称随新阈值刷新


def test_action_node_set_target_invalid_params(monkeypatch):
    result = nodes.action_node(
        {
            "action_type": "set_target",
            "action_params": {"metric": "unknown", "op": "lte", "value": 0},
            "trace": [],
        }
    )
    assert "没太听明白" in result["report"]


def test_action_node_create_alert_rule_and_dedupe(monkeypatch):
    monkeypatch.setattr(metric_alerts, "ensure_schema", lambda: False)
    metric_alerts.reset_memory_for_tests()
    state = {
        "action_type": "create_alert_rule",
        "action_params": {
            "metric": "cpl",
            "op": "gt",
            "value": 120,
            "scope_type": "all",
            "scope_value": "",
            "consecutive": 3,
        },
        "trace": [],
    }
    created = nodes.action_node(state)
    assert "已添加巡检规则" in created["report"]
    assert "连续 3 天" in created["report"] or "连续3天" in created["report"]
    rules = metric_alerts.list_rules()
    assert any(
        rule["metric"] == "cpl" and rule["consecutive_days"] == 3 for rule in rules
    )

    again = nodes.action_node(state)
    assert "已经有相同" in again["report"]
    rules_after = metric_alerts.list_rules()
    assert len(rules_after) == len(rules)


def test_detect_delete_target_command():
    action = detect_action("删除本月线索成本目标")
    assert action is not None and action.type == "delete_target"
    assert action.metric == "cpl" and action.period_type == "monthly"

    weekly = detect_action("把本周抖音 ROI 目标删掉")
    assert weekly is not None and weekly.type == "delete_target"
    assert weekly.metric == "roi" and weekly.period_type == "weekly"
    assert weekly.scope_type == "channel" and weekly.scope_value == "douyin"

    # 否定句 / 提问 / 无关指令不会误判为删除
    assert detect_action("不要删除线索成本目标") is None
    assert detect_action("如何删除线索成本目标？") is None
    assert detect_action("线索成本目标取消了吗") is None
    assert detect_action("抖音 ROI 目标删除了吗？") is None
    assert detect_action("能把线索成本目标删掉吗").type == "delete_target"
    assert detect_action("删除一条线索成本预警").type == "delete_alert_rule"


def test_detect_delete_alert_rule_command():
    action = detect_action("删除线索成本连续 3 天超过 120 的预警")
    assert action is not None and action.type == "delete_alert_rule"
    assert action.metric == "cpl" and action.op == "gt" and action.value == 120.0
    assert action.consecutive == 3

    channel = detect_action("取消抖音 ROI 预警")
    assert channel is not None and channel.type == "delete_alert_rule"
    assert channel.metric == "roi" and channel.scope_type == "channel" and channel.scope_value == "douyin"
    assert channel.op == "" and channel.value == 0.0 and channel.consecutive == 0

    plain = detect_action("把线索成本预警删掉")
    assert plain is not None and plain.type == "delete_alert_rule" and plain.metric == "cpl"
    assert detect_action("线索成本超过 120 的预警怎么删除？") is None
    assert detect_action("线索成本预警取消了吗") is None
    assert detect_action("把线索成本预警取消掉").type == "delete_alert_rule"


def test_action_node_delete_target(monkeypatch):
    monkeypatch.setattr(targets, "ensure_schema", lambda: False)
    targets.reset_memory_for_tests()
    cpl_all = targets.create_target({"metric": "cpl", "op": "lte", "target_value": 80, "period_type": "monthly"})
    cpl_channel = targets.create_target(
        {"metric": "cpl", "op": "lte", "target_value": 60, "scope_type": "channel", "scope_value": "douyin"}
    )
    roi = targets.create_target({"metric": "roi", "op": "gte", "target_value": 2, "scope_type": "channel", "scope_value": "douyin", "period_type": "weekly"})
    assert cpl_all and cpl_channel and roi

    # 指定渠道 + 周期：只删匹配的那一个
    result = nodes.action_node(
        {
            "action_type": "delete_target",
            "action_params": {
                "metric": "cpl",
                "scope_type": "channel",
                "scope_value": "douyin",
                "period_type": "monthly",
                "start_date": "",
                "end_date": "",
            },
            "trace": [],
        }
    )
    assert "已删除 1 个目标" in result["report"]
    remaining = {item["metric"] for item in targets.list_targets()}
    assert remaining == {"cpl", "roi"}
    cpl_rows = [item for item in targets.list_targets() if item["metric"] == "cpl"]
    assert len(cpl_rows) == 1 and cpl_rows[0]["scope_type"] == "all"

    # 不指定范围：删除该指标所有范围的目标
    bulk = nodes.action_node(
        {"action_type": "delete_target", "action_params": {"metric": "cpl", "scope_type": "all", "scope_value": ""}, "trace": []}
    )
    assert "已删除 1 个目标" in bulk["report"]
    assert [item["metric"] for item in targets.list_targets()] == ["roi"]

    missing = nodes.action_node(
        {"action_type": "delete_target", "action_params": {"metric": "cpl"}, "trace": []}
    )
    assert "没有找到匹配" in missing["report"]


def test_action_node_delete_alert_rule(monkeypatch):
    monkeypatch.setattr(metric_alerts, "ensure_schema", lambda: False)
    metric_alerts.reset_memory_for_tests()
    defaults = metric_alerts.list_rules()
    cost_rule = metric_alerts.create_rule(
        {"metric": "cost", "op": "gt", "threshold": 5000, "scope_type": "channel", "scope_value": "douyin", "consecutive_days": 3}
    )
    assert any(item["id"] == cost_rule["id"] for item in metric_alerts.list_rules())

    result = nodes.action_node(
        {
            "action_type": "delete_alert_rule",
            "action_params": {
                "metric": "cost",
                "op": "gt",
                "value": 5000,
                "scope_type": "channel",
                "scope_value": "douyin",
                "consecutive": 3,
            },
            "trace": [],
        }
    )
    assert "已删除 1 条巡检规则" in result["report"]
    assert all(item["id"] != cost_rule["id"] for item in metric_alerts.list_rules())

    # 按指标删除默认规则：只删该指标的规则，其它默认规则保留
    cpl_delete = nodes.action_node(
        {"action_type": "delete_alert_rule", "action_params": {"metric": "cpl", "scope_type": "all"}, "trace": []}
    )
    assert "已删除" in cpl_delete["report"]
    after = metric_alerts.list_rules()
    assert all(item["metric"] != "cpl" for item in after)
    assert len(after) == len(defaults) - 1

    missing = nodes.action_node(
        {"action_type": "delete_alert_rule", "action_params": {"metric": "cpl"}, "trace": []}
    )
    assert "没有找到匹配" in missing["report"]
