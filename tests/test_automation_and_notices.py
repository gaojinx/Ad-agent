"""M06 自动化统一入口与通知跳转：通知结构化字段、通知动作与自动化总览。"""

from __future__ import annotations

from app.core import automation, notices


def test_notice_carries_entity_route_actions_in_memory():
    """通知数据结构包含 entity_type / entity_id / route / actions（M06）。"""
    notices.reset_memory()
    owner = "test-notice-fields"
    item = notices.add_notice(
        owner,
        "anomaly",
        "指标异常：计划A",
        "线索成本超过阈值",
        entity_type="target",
        entity_id="123",
        route="/dashboard?plan=计划A",
        actions=[
            {"key": "handle", "label": "立即处理"},
            {"key": "dismiss", "label": "忽略"},
        ],
    )
    assert item["entity_type"] == "target"
    assert item["entity_id"] == "123"
    assert item["route"] == "/dashboard?plan=计划A"
    assert [action["key"] for action in item["actions"]] == ["handle", "dismiss"]

    listed = notices.list_notices(owner)
    try:
        assert listed[0]["route"] == "/dashboard?plan=计划A"
        assert listed[0]["actions"][0]["label"] == "立即处理"
    finally:
        notices.remove_notice(owner, item["id"])


def test_notice_default_actions_when_not_given():
    """未声明 actions 时给默认的 立即处理 / 稍后提醒 / 忽略。"""
    notices.reset_memory()
    owner = "test-notice-defaults"
    item = notices.add_notice(owner, "error", "标题", "细节")
    try:
        assert [action["key"] for action in item["actions"]] == ["handle", "snooze", "dismiss"]
    finally:
        notices.remove_notice(owner, item["id"])


def test_notice_snooze_and_dismiss_in_memory():
    """通知支持稍后提醒（延后未读）与忽略（不再提醒）。"""
    notices.reset_memory()
    owner = "test-notice-actions"
    item = notices.add_notice(owner, "anomaly", "指标提醒", "细节")
    try:
        snoozed = notices.snooze_notice(owner, item["id"], 30)
        assert snoozed["ok"] is True
        assert snoozed["snooze_until"]

        assert notices.dismiss_notice(owner, item["id"]) is True
        listed = notices.list_notices(owner)
        assert listed[0]["dismissed"] is True
        assert listed[0]["read"] is True
    finally:
        notices.remove_notice(owner, item["id"])


def test_automation_overview_groups_and_templates():
    """统一自动化总览包含定时任务/简报/告警分组与简报内置模板。"""
    overview = automation.overview("u1")
    assert overview["ok"] is True
    group_keys = [group["key"] for group in overview["groups"]]
    assert {"tasks", "digest", "alerts"} <= set(group_keys)
    digest_group = next(group for group in overview["groups"] if group["key"] == "digest")
    assert digest_group["items"] and digest_group["items"][0]["key"] == "digest"
    template_keys = [template["key"] for template in overview["templates"]]
    assert "digest_daily" in template_keys
    # 告警分组里能看到指标巡检 / 目标风险
    alert_keys = {item["key"] for item in next(g for g in overview["groups"] if g["key"] == "alerts")["items"]}
    assert {"metric_alerts", "target_risk"} <= alert_keys


def test_automation_run_unknown_key():
    """未知自动化项立即执行返回可读原因而不是抛错。"""
    result = automation.run_now("nonexistent")
    assert result["ok"] is False
    assert "不支持" in result["reason"]


def test_automation_routes_registered():
    """自动化总览与立即执行路由必须挂载在主应用（防止页面 404「请求的资源不存在」）。"""
    from app.main import app

    paths = app.openapi().get("paths", {})
    assert "/automation/overview" in paths
    assert "/automation/run" in paths
