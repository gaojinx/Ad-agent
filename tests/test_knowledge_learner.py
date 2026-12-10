import json
from pathlib import Path

import pytest
import yaml

from app.core import knowledge
from app.core import knowledge_learner as learner


def _insight(**overrides):
    payload = {
        "should_learn": True,
        "name": "creative_fatigue",
        "title": "素材疲劳判断",
        "keywords": ["频次", "疲劳", "素材轮换"],
        "body": (
            "- 同一素材连续投放时，先看频次和点击率是否同时恶化。\n"
            "- 点击率下降而转化率稳定，通常优先换素材而不是收窄定向。\n"
            "- 素材轮换后仍无改善，再检查定向与出价是否过窄。"
        ),
    }
    payload.update(overrides)
    return payload


def test_build_knowledge_accepts_transferable_insight():
    item = learner._build_knowledge(_insight(), "抖音素材疲劳怎么判断")

    assert item is not None
    assert item.name == "creative_fatigue"
    assert item.keywords == ("频次", "疲劳", "素材轮换")
    assert item.title == "素材疲劳判断"


def test_build_knowledge_rejects_non_learning_result():
    assert learner._build_knowledge({"should_learn": False}, "抖音素材疲劳怎么判断") is None


def test_build_knowledge_rejects_invalid_name_and_short_body():
    assert learner._build_knowledge(_insight(name="Bad Name"), "抖音素材疲劳怎么判断") is None
    assert learner._build_knowledge(_insight(body="太短"), "抖音素材疲劳怎么判断") is None


def test_build_knowledge_rejects_duplicate_name_or_keywords():
    assert learner._build_knowledge(_insight(name="industry_benchmarks"), "抖音素材疲劳怎么判断") is None
    duplicate_keywords = _insight(keywords=["基准", "行业", "水平"])
    assert learner._build_knowledge(duplicate_keywords, "抖音素材疲劳怎么判断") is None


def test_write_knowledge_creates_parsable_front_matter(tmp_path: Path):
    item = learner._build_knowledge(_insight(), "抖音素材疲劳怎么判断")
    assert item is not None

    path = learner._write_knowledge(item, root=tmp_path)
    raw = path.read_text(encoding="utf-8")

    assert path.name == "auto_creative_fatigue.md"
    assert raw.startswith("---\n")
    meta = yaml.safe_load(raw.split("---", 2)[1])
    assert meta["name"] == "auto_creative_fatigue"
    assert meta["auto"] is True
    assert meta["keywords"] == ["频次", "疲劳", "素材轮换"]
    assert meta["sources"] == ["抖音素材疲劳怎么判断"]


def test_learn_writes_knowledge_from_llm(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(learner, "KNOWLEDGE_DIR", tmp_path)
    monkeypatch.setattr(learner, "PENDING_DIR", tmp_path)
    monkeypatch.setattr(learner, "MAX_AUTO_KNOWLEDGE", 20)
    monkeypatch.setattr(learner, "_last_run", 0.0)
    monkeypatch.setattr(
        learner.llm_client,
        "chat",
        lambda *_args, **_kwargs: json.dumps(_insight(), ensure_ascii=False),
    )

    learner._learn("抖音素材疲劳怎么判断", "报告内容" * 40, [{"ctr": 0.01}])

    path = tmp_path / "auto_creative_fatigue.md"
    assert path.exists()
    assert "素材轮换" in path.read_text(encoding="utf-8")


@pytest.fixture
def isolated_knowledge(monkeypatch, tmp_path: Path):
    root = tmp_path / "knowledge"
    pending = root / "_pending"
    pending.mkdir(parents=True)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", root)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    knowledge.reload_knowledge()
    yield root, pending
    knowledge.reload_knowledge()


def test_pending_knowledge_is_not_active_until_approved(isolated_knowledge):
    root, pending = isolated_knowledge
    item = learner._build_knowledge(_insight(), "抖音素材疲劳怎么判断")
    assert item is not None
    learner._write_knowledge(item, root=pending)

    assert [doc.name for doc in knowledge.list_pending()] == ["auto_creative_fatigue"]
    assert knowledge.load_knowledge() == ()

    approved = knowledge.approve_pending("auto_creative_fatigue")

    assert approved.auto is True
    assert not list(pending.glob("*.md"))
    assert knowledge.load_knowledge()[0].name == "auto_creative_fatigue"
    assert (root / "auto_creative_fatigue.md").exists()


def test_pending_knowledge_can_be_rejected(isolated_knowledge):
    _, pending = isolated_knowledge
    item = learner._build_knowledge(_insight(), "抖音素材疲劳怎么判断")
    assert item is not None
    learner._write_knowledge(item, root=pending)

    knowledge.delete_pending("auto_creative_fatigue")

    assert knowledge.list_pending() == ()
    assert not list(pending.glob("*.md"))


def test_delete_auto_knowledge_keeps_static_docs(isolated_knowledge):
    root, pending = isolated_knowledge
    (root / "static.md").write_text(
        "---\nname: static\ntitle: 静态知识\nkeywords: [静态, 知识]\n---\n正文",
        encoding="utf-8",
    )
    item = learner._build_knowledge(_insight(), "抖音素材疲劳怎么判断")
    assert item is not None
    learner._write_knowledge(item, root=pending)
    knowledge.approve_pending("auto_creative_fatigue")
    knowledge.reload_knowledge()

    knowledge.delete_auto("auto_creative_fatigue")

    assert [doc.name for doc in knowledge.load_knowledge()] == ["static"]
    with pytest.raises(ValueError):
        knowledge.delete_auto("static")
