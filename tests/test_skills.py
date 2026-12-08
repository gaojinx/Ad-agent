"""技能注册表与 gen_sql 技能注入测试。"""

from types import SimpleNamespace

from app.core import nodes
from app.skills import list_skills, reload_skills, select_skill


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
