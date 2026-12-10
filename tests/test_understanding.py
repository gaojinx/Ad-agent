import pytest

from app.core import nodes
from app.core.graph import route_understand


class UnderstandingLLM:
    available = True
    last_usage = {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}

    def __init__(self, payload: str):
        self.payload = payload
        self.calls = 0
        self.prompts: list[str] = []

    def chat(self, *args, **kwargs):
        self.calls += 1
        if len(args) >= 2:
            self.prompts.append(str(args[1]))
        return self.payload


def test_understand_skips_simple_data_question(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {"question": "最近7天各渠道消耗", "original_question": "最近7天各渠道消耗"}
    )

    assert llm.calls == 0
    assert "question" not in result
    assert not result.get("trace")


def test_understand_triggers_ellipsis_without_quote(monkeypatch):
    llm = UnderstandingLLM(
        '{"normalized_question":"最近7天抖音渠道的消耗和线索成本",'
        '"intent_hint":"in_scope","needs_clarification":false,'
        '"clarification_question":"","reason":"补全省略的渠道和指标"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {"question": "那抖音呢", "original_question": "那抖音呢"}
    )

    assert llm.calls == 1
    assert result["question"] == "最近7天抖音渠道的消耗和线索成本"


def test_understand_normalizes_quoted_followup(monkeypatch):
    llm = UnderstandingLLM(
        '{"normalized_question":"再讲一个类似的笑话",'
        '"intent_hint":"out_of_scope","needs_clarification":false,'
        '"clarification_question":"","reason":"承接引用的笑话"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "context_summary": (
                "【用户引用的上一条问答】\n"
                "用户：给我讲个笑话\n"
                "助手：老板问员工为什么迟到。"
            ),
        }
    )

    assert llm.calls == 1
    assert result["question"] == "再讲一个类似的笑话"
    assert result["normalized_question"] == "再讲一个类似的笑话"
    assert result["understanding_applied"] is True
    assert result["trace"][-1]["node"] == "understand"


def test_understand_recent_dialogue_keeps_followup_context(monkeypatch):
    llm = UnderstandingLLM(
        '{"normalized_question":"再讲一个类似的笑话",'
        '"intent_hint":"out_of_scope","needs_clarification":false,'
        '"clarification_question":"","reason":"承接最近一次笑话"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "history": [
                {"role": "user", "content": "给我讲个笑话"},
                {"role": "assistant", "content": "好呀，来一个：老板问员工为什么迟到。"},
                {"role": "user", "content": "你是谁可以干什么"},
                {"role": "assistant", "content": "我是短视频投放数据分析助手。"},
                {"role": "user", "content": "再来一个"},
                {"role": "assistant", "content": "您想要再来一个什么？"},
            ],
        }
    )

    assert llm.calls == 1
    assert "给我讲个笑话" in llm.prompts[0]
    assert "您想要再来一个什么" in llm.prompts[0]
    assert result["question"] == "再讲一个类似的笑话"
    assert result["understanding_applied"] is True


def test_understand_routes_to_clarify_when_context_is_missing(monkeypatch):
    llm = UnderstandingLLM(
        '{"normalized_question":"这个呢",'
        '"intent_hint":"unknown","needs_clarification":true,'
        '"clarification_question":"你指的是哪个计划或渠道？","reason":"缺少指代对象"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {"question": "这个呢", "original_question": "这个呢"}
    )

    assert result["needs_clarification"] is True
    assert result["clarify_message"] == "你指的是哪个计划或渠道？"
    assert route_understand(result) == "clarify"


def test_understand_skips_explicit_task_command(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "查看这个任务的状态",
            "original_question": "查看这个任务的状态",
            "user_references": [{"type": "task", "label": "#1「日报」", "value": "task-1"}],
        }
    )

    assert llm.calls == 0
    assert "question" not in result
    assert not result.get("trace")


def test_understand_falls_back_on_invalid_json(monkeypatch):
    llm = UnderstandingLLM("这不是 JSON")
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "context_summary": "【用户引用的上一条问答】\n用户：讲个笑话\n助手：好呀。",
        }
    )

    assert result["normalized_question"] == "再来一个"
    assert "question" not in result
    assert result["trace"][-1]["status"] == "skipped"


def test_understand_disabled_by_setting(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)
    monkeypatch.setattr(nodes.get_settings(), "understanding_enabled", False)

    result = nodes.understand_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "context_summary": "【用户引用的上一条问答】\n用户：讲个笑话\n助手：好呀。",
        }
    )

    assert llm.calls == 0
    assert "question" not in result
    assert not result.get("trace")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
