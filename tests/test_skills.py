"""技能注册表与 gen_sql 技能注入测试。"""

from types import SimpleNamespace

import pytest

from app.core import nodes
from app.skills import list_skills, reload_skills, select_skill


@pytest.fixture
def auto_skills(monkeypatch):
    """临时加载自动学习技能，用于验证路由边界。"""
    monkeypatch.setenv("SKILL_LOAD_AUTO", "1")
    reload_skills()
    yield
    monkeypatch.setenv("SKILL_LOAD_AUTO", "0")
    reload_skills()


def test_builtin_skills_loaded():
    reload_skills()
    names = {item["name"] for item in list_skills()}
    assert {"anomaly_diagnosis", "channel_compare", "daily_report"} <= names


def test_select_anomaly_skill():
    skill = select_skill("最近7天有没有线索成本异常的计划")
    assert skill is not None and skill.name == "anomaly_diagnosis"


def test_select_channel_compare_skill():
    skill = select_skill("上周抖音和快手渠道消耗对比")
    assert skill is not None and skill.name == "channel_compare"


def test_select_daily_report_skill():
    skill = select_skill("生成昨日投放日报")
    assert skill is not None and skill.name == "daily_report"


def test_no_skill_for_plain_question():
    assert select_skill("上周各计划的消耗和线索成本") is None


def test_dimension_phrase_not_routed_to_auto_skill(auto_skills):
    """只有维度短语/指标词的问题不应命中自动技能。"""
    assert select_skill("最近7天各渠道的平均点击率") is None
    assert select_skill("最近7天各创意的消耗和线索成本") is None


def test_anomaly_skill_beats_auto_metric_skill(auto_skills):
    """“线索成本异常”“投产比异常”必须落到异常诊断，而不是指标解读技能。"""
    for question in ("最近7天有没有线索成本异常的计划", "最近7天有没有投产比异常的计划"):
        skill = select_skill(question)
        assert skill is not None and skill.name == "anomaly_diagnosis"


def test_auto_skill_routes_with_specific_intent(auto_skills):
    """带明确意图词（最差/排名）的自动技能仍应正常命中。"""
    skill = select_skill("上周投产比最差的三个计划")
    assert skill is not None and skill.name == "plan_roi_rank"


def test_gen_sql_records_skill_without_llm(monkeypatch):
    fake = SimpleNamespace(available=False, last_usage={})
    monkeypatch.setattr(nodes, "llm_client", fake)
    result = nodes.gen_sql_node(
        {
            "question": "最近7天线索成本异常的计划",
            "original_question": "最近7天线索成本异常的计划",
        }
    )
    assert result["skill_name"] == "anomaly_diagnosis"
    assert result["trace"][-1]["skill"] == "anomaly_diagnosis"


def test_gen_sql_no_skill_without_llm(monkeypatch):
    fake = SimpleNamespace(available=False, last_usage={})
    monkeypatch.setattr(nodes, "llm_client", fake)
    result = nodes.gen_sql_node(
        {
            "question": "上周各计划的消耗和线索成本",
            "original_question": "上周各计划的消耗和线索成本",
        }
    )
    assert result["skill_name"] == ""
    assert result["trace"][-1]["skill"] == "none"
