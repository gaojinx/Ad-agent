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
