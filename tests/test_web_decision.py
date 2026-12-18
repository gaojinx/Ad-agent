"""AI 联网判定：由模型决定是否联网、检索词与下一步模型/提示词。"""

import json
from types import SimpleNamespace

from app.core import nodes


class DecisionLLM:
    available = True
    last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    last_meta = {}

    def __init__(self, decision, answer="这是回答。"):
        self.decision = decision
        self.answer = answer
        self.calls: list[dict] = []

    def chat(self, system="", user="", **kwargs):
        self.calls.append({"system": system, "user": user, "kwargs": kwargs})
        if kwargs.get("json_mode"):
            if isinstance(self.decision, Exception):
                raise self.decision
            return self.decision
        return self.answer


def _settings(enabled: bool = True):
    return SimpleNamespace(web_search_enabled=enabled)


def test_decide_web_need_uses_ai_and_passes_dialogue_context(monkeypatch):
    fake = DecisionLLM(
        json.dumps(
            {"need_web": True, "query": "杭州 明天 天气", "reason": "天气需实时信息"},
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    decision = nodes._decide_web_need(
        "那明天呢",
        {
            "history": [
                {"role": "user", "content": "今天杭州天气怎么样"},
                {"role": "assistant", "content": "今天杭州多云。"},
            ]
        },
    )

    assert decision == {
        "need_web": True,
        "query": "杭州 明天 天气",
        "reason": "天气需实时信息",
        "source": "llm",
    }
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["kwargs"]["json_mode"] is True
    assert call["kwargs"]["temperature"] == 0
    assert "今天杭州天气怎么样" in call["user"]
    assert "那明天呢" in call["user"]


def test_ai_decision_false_overrides_keyword_rule(monkeypatch):
    """问题里即使带“今天”等规则关键词，AI 判定无需联网时也不联网。"""
    fake = DecisionLLM(
        json.dumps(
            {"need_web": False, "query": "", "reason": "文案创作无需实时信息"},
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    decision = nodes._decide_web_need("今天帮我写一段广告文案")

    assert decision["need_web"] is False
    assert decision["query"] == ""
    assert decision["source"] == "llm"


def test_decision_falls_back_to_keyword_rule_when_ai_output_invalid(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", DecisionLLM("这不是 JSON"))
    monkeypatch.setattr(nodes, "_needs_web_lookup", lambda _q: True)

    decision = nodes._decide_web_need("今天杭州天气怎么样")

    assert decision["need_web"] is True
    assert decision["query"] == "今天杭州天气怎么样"
    assert decision["source"] == "rule"


def test_decision_falls_back_when_ai_raises(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", DecisionLLM(RuntimeError("boom")))
    monkeypatch.setattr(nodes, "_needs_web_lookup", lambda _q: False)

    decision = nodes._decide_web_need("写一首关于秋天的诗")

    assert decision["need_web"] is False
    assert decision["query"] == ""
    assert decision["source"] == "rule"


def test_decision_fills_query_when_ai_omits_it(monkeypatch):
    fake = DecisionLLM(
        json.dumps({"need_web": True, "query": "", "reason": "需要实时信息"}, ensure_ascii=False)
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    decision = nodes._decide_web_need("帮我搜索一下最近的黄金价格")

    assert decision["need_web"] is True
    assert "黄金价格" in decision["query"]
    assert not decision["query"].startswith("帮我搜索")


def test_general_answer_uses_ai_query_search_and_web_profile(monkeypatch):
    fake = DecisionLLM(
        json.dumps(
            {"need_web": True, "query": "杭州 明天 天气", "reason": "天气实时变化"},
            ensure_ascii=False,
        ),
        answer="明天杭州多云，12~18℃。",
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "get_settings", lambda: _settings(True))
    monkeypatch.setattr(
        nodes,
        "web_model_profile",
        lambda _settings: {"name": "联网模型", "model": "web"},
    )
    searched: list[str] = []

    def fake_lookup(query: str):
        searched.append(query)
        return (
            "【联网检索结果】杭州明天多云",
            {
                "ok": True,
                "provider": "bocha",
                "query": query,
                "count": 2,
                "urls": ["https://example.com/weather"],
            },
        )

    monkeypatch.setattr(nodes, "_web_lookup_context", fake_lookup)

    result = nodes.general_answer_node(
        {
            "question": "那明天呢",
            "context_summary": "用户问：今天杭州天气怎么样",
            "trace": [],
        }
    )

    assert searched == ["杭州 明天 天气"]
    assert result["general_answer"] is True
    assert result["web_decision"]["need_web"] is True
    assert result["web_decision"]["source"] == "llm"
    assert result["web_lookup"]["query"] == "杭州 明天 天气"
    assert result["web_lookup"]["reason"] == "天气实时变化"
    answer_calls = [call for call in fake.calls if not call["kwargs"].get("json_mode")]
    assert len(answer_calls) == 1
    answer_call = answer_calls[0]
    assert answer_call["kwargs"]["profile"]["name"] == "联网模型"
    assert "联网检索" in answer_call["system"]
    assert "杭州明天多云" in answer_call["user"]
    assert "AI 判断需联网" in result["trace"][-1]["summary"]


def test_general_answer_skips_search_when_ai_says_not_needed(monkeypatch):
    fake = DecisionLLM(
        json.dumps(
            {"need_web": False, "query": "", "reason": "文案创作无需实时信息"},
            ensure_ascii=False,
        ),
        answer="这里是一段广告文案。",
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "get_settings", lambda: _settings(True))
    monkeypatch.setattr(
        nodes,
        "_web_lookup_context",
        lambda _q: (_ for _ in ()).throw(AssertionError("AI 判断无需联网时不应检索")),
    )

    result = nodes.general_answer_node(
        {"question": "今天帮我写一段广告文案", "trace": []}
    )

    assert result["general_answer"] is True
    assert result["web_decision"] == {
        "need_web": False,
        "query": "",
        "reason": "文案创作无需实时信息",
        "source": "llm",
    }
    assert "web_lookup" not in result
    answer_call = [call for call in fake.calls if not call["kwargs"].get("json_mode")][0]
    assert answer_call["kwargs"].get("profile") is None
    assert "联网检索" not in answer_call["system"]


def test_general_answer_respects_disabled_search_but_keeps_ai_decision(monkeypatch):
    fake = DecisionLLM(
        json.dumps(
            {"need_web": True, "query": "杭州 明天 天气", "reason": "天气需实时信息"},
            ensure_ascii=False,
        ),
        answer="联网检索当前已关闭，暂时无法获取实时天气。",
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "get_settings", lambda: _settings(False))
    monkeypatch.setattr(
        nodes,
        "_web_lookup_context",
        lambda _q: (_ for _ in ()).throw(AssertionError("联网关闭时不应发起检索")),
    )

    result = nodes.general_answer_node({"question": "明天杭州天气怎么样", "trace": []})

    assert result["general_answer"] is True
    assert result["web_decision"]["need_web"] is True
    assert result["web_decision"]["search_enabled"] is False
    assert result["web_lookup"]["ok"] is False
    assert "关闭" in result["web_lookup"]["error"]
    assert "联网检索已关闭" in result["trace"][-1]["summary"]
    answer_call = [call for call in fake.calls if not call["kwargs"].get("json_mode")][0]
    assert "联网检索已关闭" in answer_call["user"]


def test_general_answer_retries_original_question_when_ai_query_has_no_results(monkeypatch):
    fake = DecisionLLM(
        json.dumps(
            {"need_web": True, "query": "杭州明日天气", "reason": "需要实时天气"},
            ensure_ascii=False,
        ),
        answer="明天杭州晴。",
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "get_settings", lambda: _settings(True))
    monkeypatch.setattr(nodes, "web_model_profile", lambda _settings: None)
    queries: list[str] = []

    def fake_lookup(query: str):
        queries.append(query)
        if query == "杭州明日天气":
            return "", {"ok": False, "provider": "bocha", "error": "检索未返回可用结果"}
        return (
            "【联网检索结果】杭州明天晴",
            {
                "ok": True,
                "provider": "bocha",
                "query": query,
                "count": 1,
                "urls": ["https://example.com/retry"],
            },
        )

    monkeypatch.setattr(nodes, "_web_lookup_context", fake_lookup)

    result = nodes.general_answer_node(
        {"question": "明天杭州天气怎么样", "trace": []}
    )

    assert queries == ["杭州明日天气", "明天杭州天气怎么样"]
    assert result["web_lookup"]["ok"] is True
    assert result["web_lookup"]["query"] == "明天杭州天气怎么样"
    answer_call = [call for call in fake.calls if not call["kwargs"].get("json_mode")][0]
    assert "杭州明天晴" in answer_call["user"]
    # 配置了联网模型才切模型；未配置时沿用主模型，但联网提示词仍然生效
    assert answer_call["kwargs"].get("profile") is None
    assert "联网检索" in answer_call["system"]
