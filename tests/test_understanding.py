import pytest

from app.core import nodes
from app.core.graph import public_response, route_intent, route_understand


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


def test_understand_skips_named_brand_data_question(monkeypatch):
    """「鱼跃这个品牌」是同位语，不是指代追问，不能触发澄清反问。"""
    llm = UnderstandingLLM(
        '{"normalized_question":"查一下鱼跃这个品牌的数据",'
        '"intent_hint":"in_scope","needs_clarification":true,'
        '"clarification_question":"请问您想查询鱼跃品牌的哪些具体数据或指标？","reason":"缺指标"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "查一下鱼跃这个品牌的数据",
            "original_question": "查一下鱼跃这个品牌的数据",
        }
    )

    assert llm.calls == 0
    assert not result.get("needs_clarification")
    assert result.get("normalized_question") == "查一下鱼跃这个品牌的数据"
    assert "question" not in result
    assert route_understand(result) == "intent"
    # 真正缺少指代对象的短问句仍进入理解节点
    should, reason = nodes._should_understand(
        {"question": "这个品牌的数据", "original_question": "这个品牌的数据"},
        "这个品牌的数据",
    )
    assert should is True
    assert reason in ("指代承接", "短句追问")


def test_understand_skips_any_entity_matched_imported_table(monkeypatch):
    """换任意品牌/问法：只要真实命中导入表，就不应触发理解反问。"""
    llm = UnderstandingLLM(
        '{"normalized_question":"给鱼跃品牌的账号分类",'
        '"intent_hint":"in_scope","needs_clarification":true,'
        '"clarification_question":"请问您想查询哪些品牌的数据？","reason":"缺对象"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)
    monkeypatch.setattr(
        nodes.meta_store,
        "match_imported_table",
        lambda question, engine=None: {"table_name": "imp_bilibili"},
    )

    result = nodes.understand_node(
        {
            "question": "给鱼跃品牌的账号分类",
            "original_question": "给鱼跃品牌的账号分类",
        }
    )

    assert llm.calls == 0
    assert not result.get("needs_clarification")


def test_should_understand_broad_appositive_without_db_match(monkeypatch):
    monkeypatch.setattr(
        nodes.meta_store, "match_imported_table", lambda question, engine=None: None
    )
    for question in (
        "查一下小米这个牌子的数据",
        "小米这家公司的数据怎么样",
        "帮我看看华为最近7天消耗",
    ):
        should, _reason = nodes._should_understand(
            {"question": question, "original_question": question}, question
        )
        assert should is False, question

    # 没有具体名称的“这个牌子”仍然是真正的指代追问
    should, _reason = nodes._should_understand(
        {"question": "这个牌子的数据", "original_question": "这个牌子的数据"},
        "这个牌子的数据",
    )
    assert should is True


def test_intent_node_forces_in_scope_for_matched_imported_entity(monkeypatch):
    monkeypatch.setattr(
        nodes.meta_store,
        "match_imported_table",
        lambda question, engine=None: {"table_name": "imp_bilibili"},
    )

    result = nodes.intent_node(
        {"question": "小米怎么样", "original_question": "小米怎么样", "trace": []}
    )

    assert result["intent"] == "in_scope"
    assert "imp_bilibili" in result["intent_reason"]
    assert result["trace"][-1]["summary"] == "in_scope(imported:imp_bilibili)"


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


def test_metric_reference_definition_answers_without_llm(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)
    state = {
        "question": "是什么",
        "original_question": "是什么",
        "user_references": [{"type": "metric", "label": "线索成本", "value": "cpl"}],
        "trace": [],
    }

    understood = nodes.understand_node(state)
    assert llm.calls == 0
    assert understood["understanding_applied"] is True
    assert understood["question"] == "线索成本是什么"
    state.update(understood)

    intent = nodes.intent_node(state)
    assert intent["intent"] == "out_of_scope"
    assert intent["metric_definition"] is True
    state.update(intent)
    assert route_intent(state) == "general_answer"

    answer = nodes.general_answer_node(state)
    assert "线索成本" in answer["report"]
    assert "消耗 ÷ 线索数" in answer["report"]
    assert answer["general_answer"] is True


def test_typo_correction_handles_common_ad_terms_and_short_inputs():
    from app.core import typo

    assert typo.correct("前台") == ("前天", [("前台", "前天")])
    assert typo.correct("帮我看看昨天销耗")[0] == "帮我看看昨天消耗"
    assert typo.correct("点机率")[0] == "点击率"
    assert typo.correct("转画率") == ("转化率", [("转画率", "转化率")])
    assert typo.correct("线锁成本")[0] == "线索成本"
    # 已正确的词和常见非领域词不误改
    for text in ("消耗", "计算", "前台业务", "这个呢", "抖音"):
        assert typo.correct(text) == (text, [])


def test_understand_builds_tool_context_from_task_reference_and_tolerates_typo(monkeypatch):
    import app.core.scheduler as scheduler

    monkeypatch.setattr(
        scheduler,
        "get_task",
        lambda task_id, owner_id=None: {
            "id": task_id,
            "seq": 1,
            "name": "日报",
            "question": "生成昨日投放日报",
            "execution_mode": "script",
            "frequency": "daily",
            "time": "09:00",
            "last_run_at": "2026-12-21T09:00:00",
            "last_status": "success",
            "last_date_start": "2026-12-20",
            "last_date_end": "2026-12-20",
            "owner_id": owner_id,
        },
    )
    monkeypatch.setattr(scheduler, "task_code", lambda task: f"#{task['seq']}")
    llm = UnderstandingLLM(
        '{"normalized_question":"生成前天投放日报",'
        '"intent_hint":"in_scope","needs_clarification":false,'
        '"clarification_question":"","reason":"引用日报任务并把前台纠正为前天"}'
    )
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {
            "question": "前台",
            "original_question": "前台",
            "user_id": "u-1",
            "user_references": [{"type": "task", "label": "#1「日报」", "value": "task-1"}],
            "trace": [],
        }
    )

    assert llm.calls == 1
    prompt = llm.prompts[0]
    assert "任务问题：生成昨日投放日报" in prompt
    assert "执行方式：脚本取数+AI分析" in prompt
    assert "可用指标：" in prompt
    assert "前台" in prompt and "前天" in prompt
    assert result["question"] == "生成前天投放日报"
    assert result["needs_clarification"] is False
    assert result["typo_fixes"] == [{"from": "前台", "to": "前天"}]


def test_understand_metric_and_table_references_include_definitions(monkeypatch):
    state = {
        "user_references": [
            {"type": "metric", "label": "线索成本", "value": "cpl"},
            {"type": "table", "label": "投放日统计事实表", "value": "ad_stat"},
        ]
    }
    text = nodes._understanding_references(state)
    assert "指标「线索成本」" in text
    assert "cost / leads" in text
    assert "数据表「投放日统计事实表」" in text
    assert "stat_date" in text


def test_understand_applies_typo_correction_even_when_llm_not_needed(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.understand_node(
        {"question": "前天销耗多少", "original_question": "前天销耗多少", "trace": []}
    )

    assert llm.calls == 0
    assert result["question"] == "前天消耗多少"
    assert result["typo_fixes"] == [{"from": "销耗", "to": "消耗"}]
    assert result["trace"][-1]["node"] == "understand"


def test_intent_recognizes_domain_keyword_after_typo_fix(monkeypatch):
    llm = UnderstandingLLM("{}")
    monkeypatch.setattr(nodes, "llm_client", llm)

    result = nodes.intent_node(
        {"question": "昨天销耗怎么样", "original_question": "昨天销耗怎么样", "trace": []}
    )

    assert result["intent"] == "in_scope"


def test_public_response_keeps_explicit_references():
    references = [
        {"type": "metric", "label": "线索成本", "value": "cpl"},
        {"type": "table", "label": "投放明细表", "value": "ad_stat"},
    ]
    payload = public_response(
        {
            "request_id": "req-1",
            "question": "是什么",
            "intent": "out_of_scope",
            "report": "x",
            "user_references": references,
        }
    )

    assert payload["references"] == references


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
