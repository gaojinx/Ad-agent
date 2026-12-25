"""行业知识库测试：关键词路由、格式化与开关。"""

from app.core import knowledge


def teardown_function():
    knowledge.reload_knowledge()


def test_select_routes_diagnosis_playbook():
    docs = knowledge.select_knowledge("为什么最近线索成本突然上涨")
    assert docs and docs[0].name == "diagnosis_playbook"


def test_select_routes_benchmarks_and_calendar():
    assert knowledge.select_knowledge("最近点击率水平怎么样")[0].name == "industry_benchmarks"
    assert knowledge.select_knowledge("双11期间消耗上涨正常吗")[0].name == "marketing_calendar"


def test_select_returns_empty_without_hits():
    assert knowledge.select_knowledge("今天天气如何") == []


def test_format_knowledge_includes_title_and_caps_length():
    docs = knowledge.load_knowledge()
    assert docs, "知识库应有内容"
    text = knowledge.format_knowledge(docs)
    # 至少完整收录首个文档的标题段，且总长受上限约束（知识库可随时扩充文档）
    assert text.startswith(f"【{docs[0].title}】")
    assert len(text) <= knowledge.MAX_SECTION_CHARS


def test_knowledge_disabled_switch(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_ENABLED", "0")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        assert knowledge.select_knowledge("为什么线索成本上涨") == []
    finally:
        get_settings.cache_clear()


def test_auto_knowledge_can_be_written_and_routed(tmp_path, monkeypatch):
    active = tmp_path / "knowledge"
    pending = tmp_path / "pending"
    active.mkdir()
    pending.mkdir()
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    knowledge.reload_knowledge()
    try:
        doc = knowledge.write_auto(
            name="auto_douyin_rule",
            title="抖音电商投放新规",
            keywords=["抖音", "投放新规", "素材审核"],
            body=(
                "- 素材审核更严格，建议提高素材轮换频率。\n"
                "- 投放出价要结合计划起量节奏逐步调整，避免频繁改价。\n"
                "- 复盘时关注审核状态与转化成本的变化。"
            ),
            sources=["https://example.com/article"],
            created_at="2026-12-21T10:00:00",
            learned_by="web_learn",
        )
        assert doc.auto is True
        assert [item.name for item in knowledge.load_knowledge()] == ["auto_douyin_rule"]
        selected = knowledge.select_knowledge("抖音投放有什么新规")
        assert [item.name for item in selected] == ["auto_douyin_rule"]
        formatted = knowledge.format_knowledge(selected)
        assert "【抖音电商投放新规】（自动学习）" in formatted
        refs = knowledge.refs(selected)
        assert refs[0]["name"] == "auto_douyin_rule"
        assert refs[0]["title"] == "抖音电商投放新规"
        assert refs[0]["auto"] is True
        # M11：引用知识带上来源与版本（创建时间）
        assert refs[0]["sources"] == ["https://example.com/article"]
        assert refs[0]["version"] == "2026-12-21T10:00:00"
    finally:
        knowledge.reload_knowledge()


def test_select_prefers_auto_knowledge_on_equal_score(tmp_path, monkeypatch):
    active = tmp_path / "knowledge"
    pending = tmp_path / "pending"
    active.mkdir()
    pending.mkdir()
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    (active / "static_rule.md").write_text(
        "---\nname: static_rule\ntitle: 内置规则\nkeywords: [投放]\n---\n\n内置规则正文",
        encoding="utf-8",
    )
    knowledge.write_auto(
        name="auto_rule",
        title="新学习规则",
        keywords=["投放"],
        body=(
            "- 自动学习知识正文：投放后需要持续关注转化成本、素材审核状态与计划起量节奏的变化，"
            "并根据数据表现调整素材轮换和出价策略。"
        ),
        learned_by="web_learn",
    )
    knowledge.reload_knowledge()
    try:
        selected = knowledge.select_knowledge("投放问题", top_k=1)
        assert [item.name for item in selected] == ["auto_rule"]
    finally:
        knowledge.reload_knowledge()


def test_general_answer_injects_auto_knowledge_and_returns_refs(tmp_path, monkeypatch):
    from app.core import nodes

    active = tmp_path / "knowledge"
    pending = tmp_path / "pending"
    active.mkdir()
    pending.mkdir()
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    knowledge.reload_knowledge()
    knowledge.write_auto(
        name="auto_douyin_rule",
        title="抖音电商投放新规",
        keywords=["抖音", "投放新规", "素材审核"],
        body=(
            "- 素材审核更严格，建议提高素材轮换频率。\n"
            "- 投放出价要结合计划起量节奏逐步调整，避免频繁改价。\n"
            "- 复盘时关注审核状态与转化成本的变化。"
        ),
        sources=["https://example.com/article"],
        learned_by="web_learn",
    )

    class FakeLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        last_meta = {}

        def __init__(self):
            self.user = ""

        def chat(self, system="", user="", **kwargs):
            self.user = user
            return "根据知识库，近期素材审核会更严格。\n知识库参考：抖音电商投放新规"

    fake = FakeLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(
        nodes,
        "_decide_web_need",
        lambda *_a, **_k: {"need_web": False, "query": "", "reason": "", "source": "rule"},
    )
    try:
        result = nodes.general_answer_node(
            {"question": "抖音电商投放有什么新规", "trace": []}
        )
    finally:
        knowledge.reload_knowledge()

    assert result["general_answer"] is True
    assert "【行业知识库参考" in fake.user
    assert "【抖音电商投放新规】（自动学习）" in fake.user
    assert "知识库参考：<标题>" in fake.user
    ref = result["knowledge_refs"][0]
    assert ref["name"] == "auto_douyin_rule"
    assert ref["title"] == "抖音电商投放新规"
    assert ref["auto"] is True
    assert ref["sources"] == ["https://example.com/article"]
