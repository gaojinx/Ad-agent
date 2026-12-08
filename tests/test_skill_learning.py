"""自动学习技能的校验与落盘测试。"""

from app.skills import learner
from app.skills.registry import _parse_skill


def _insight(**overrides):
    data = {
        "should_learn": True,
        "name": "weekly_channel_efficiency",
        "title": "渠道效率周对比",
        "description": "按周对比各渠道消耗与线索成本",
        "keywords": ["渠道效率", "周对比", "线索成本"],
        "guidance": "- 按 channel 聚合\n- 对比消耗与线索成本\n- 指出最高与最低渠道",
    }
    data.update(overrides)
    return data


def test_build_skill_accepts_valid_insight():
    skill = learner._build_skill(_insight(), "各渠道每周效率对比")
    assert skill is not None
    assert skill.name == "weekly_channel_efficiency"
    assert skill.keywords == ("渠道效率", "周对比", "线索成本")


def test_build_skill_rejects_one_off():
    assert learner._build_skill(_insight(should_learn=False), "这个计划怎么样") is None


def test_build_skill_rejects_duplicate_name():
    insight = _insight(name="anomaly_diagnosis", keywords=["异常", "超标"])
    assert learner._build_skill(insight, "异常诊断") is None


def test_build_skill_rejects_invalid_name():
    assert learner._build_skill(_insight(name="Bad-Name"), "各渠道每周效率对比") is None


def test_build_skill_rejects_short_guidance():
    assert learner._build_skill(_insight(guidance="太短"), "各渠道每周效率对比") is None


def test_write_skill_roundtrip(tmp_path):
    skill = learner._build_skill(_insight(), "各渠道每周效率对比")
    path = learner._write_skill(skill, root=tmp_path)
    parsed = _parse_skill(path)
    assert parsed is not None
    assert parsed.auto is True
    assert parsed.name == "weekly_channel_efficiency"
    assert "按 channel 聚合" in parsed.guidance
