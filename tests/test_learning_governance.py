"""M11 自动学习治理：待审核技能、知识停用与来源/版本展示。"""

from __future__ import annotations

import pytest

from app.core import knowledge
from app.skills import registry


def test_pending_skill_lifecycle(tmp_path, monkeypatch):
    """自动技能落待审核区 → 通过后才进技能库参与路由；丢弃则删除。"""
    library = tmp_path / "library"
    pending = library / "_pending"
    library.mkdir()
    pending.mkdir()
    monkeypatch.setattr(registry, "LIBRARY_DIR", library)
    monkeypatch.setattr(registry, "PENDING_DIR", pending)
    monkeypatch.setenv("SKILL_LOAD_AUTO", "1")
    registry.reload_skills()

    name = "auto_demo_pending"
    directory = pending / name
    directory.mkdir()
    (directory / "SKILL.md").write_text(
        "---\nname: demo_pending\ntitle: 待审核技能\ndescription: 待审核\n"
        "keywords: [新品, 起量]\npriority: 1\nauto: true\n---\n\n- 先看新品起量节奏\n",
        encoding="utf-8",
    )
    assert [item["name"] for item in registry.list_pending_skills()] == ["demo_pending"]
    # 待审核技能不在路由里
    assert registry.load_skills() == ()

    approved = registry.approve_pending_skill(name)
    assert approved["name"] == "demo_pending"
    assert [item.name for item in registry.load_skills()] == ["demo_pending"]
    assert registry.list_pending_skills() == []
    # 版本字段（M11 回答展示来源与版本）
    assert approved.get("version")

    # 再放一个待审核技能测试丢弃
    other = pending / "auto_to_reject"
    other.mkdir()
    (other / "SKILL.md").write_text(
        "---\nname: to_reject\ntitle: 要丢弃\ndescription: x\nkeywords: [测试]\npriority: 1\nauto: true\n---\n\n- 内容\n",
        encoding="utf-8",
    )
    assert registry.reject_pending_skill("auto_to_reject") is True
    assert registry.list_pending_skills() == []


def test_skill_learner_writes_to_pending_by_default(tmp_path, monkeypatch):
    """默认配置下自动学习技能写入待审核区，不直接进入技能库。"""
    from app.skills import learner

    pending = tmp_path / "_pending"
    monkeypatch.setattr(learner, "PENDING_DIR", pending)
    monkeypatch.setattr(learner, "LIBRARY_DIR", tmp_path / "library")
    skill = learner.LearnedSkill(
        name="promo_rhythm",
        title="大促节奏",
        description="大促分析",
        keywords=("大促", "节奏"),
        guidance="- 先看大促前 3 天起量节奏，再对比日常基线，最后给出预算建议。",
        question="大促最近怎么投放的",
    )
    path = learner._write_skill(skill)
    assert pending in path.parents
    assert path.name == "SKILL.md"
    assert "auto: true" in path.read_text(encoding="utf-8")


def test_knowledge_disable_excludes_from_selection(tmp_path, monkeypatch):
    """自动知识停用后不再参与 select_knowledge 引用（M11）。"""
    active = tmp_path / "knowledge"
    pending = tmp_path / "pending"
    active.mkdir()
    pending.mkdir()
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    knowledge.reload_knowledge()
    knowledge.write_auto(
        name="auto_toggle_demo",
        title="抖音投放规则",
        keywords=["抖音", "投放规则"],
        body="这是一段足够长的自动知识正文，用于验证停用后不再参与问答引用检索的行为，补充一些说明文字确保长度达标。",
        created_at="2026-12-21T10:00:00",
    )
    try:
        assert knowledge.select_knowledge("抖音投放规则是什么")
        doc = knowledge.set_enabled("auto_toggle_demo", False)
        assert doc.name == "auto_toggle_demo"
        assert knowledge.select_knowledge("抖音投放规则是什么") == []
        knowledge.set_enabled("auto_toggle_demo", True)
        assert knowledge.select_knowledge("抖音投放规则是什么")
    finally:
        knowledge.set_enabled("auto_toggle_demo", True)
        knowledge.reload_knowledge()
