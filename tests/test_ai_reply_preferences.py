from __future__ import annotations

from app.core import nodes


class FakeLLM:
    available = True
    last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    last_call_model = {"model": "fake", "name": "fake"}
    last_meta: dict = {}

    def __init__(self) -> None:
        self.user_prompts: list[str] = []
        self.kwargs: dict = {}

    def chat(self, *, system: str, user: str, **kwargs):
        self.user_prompts.append(user)
        self.kwargs = kwargs
        return '{"shape":"summary","answer":"近 7 天消耗合计 2100 元，计划A 与计划B 均正常。","suggestions":[]}'


def test_gen_report_injects_long_term_preferences(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "_eval_fast", lambda: False)
    monkeypatch.setattr(nodes, "_resolve_thinking", lambda state: ("fast", "测试"))
    monkeypatch.setattr(nodes, "_answer_shape", lambda state: "summary")
    monkeypatch.setattr(nodes, "_shape_brief", lambda shape, state: "summary")
    monkeypatch.setattr(nodes, "_report_visible_limit", lambda state: 20)
    monkeypatch.setattr(nodes, "_data_scope_note", lambda state: "全量 2 行")
    monkeypatch.setattr(nodes, "_field_legend", lambda columns: "cost=消耗（元）")
    monkeypatch.setattr(nodes, "_previous_answer_opening", lambda state: "")
    monkeypatch.setattr(nodes.baseline_store, "account_baseline_note", lambda *a, **k: "无")
    monkeypatch.setattr(nodes.knowledge, "select_knowledge", lambda question: [])
    monkeypatch.setattr(nodes.feedback_store, "prompt_sections", lambda question: ("", ""))
    monkeypatch.setattr(
        nodes.memory_store, "preference_prompt", lambda user_id, **kw: "- 以后回答简短点"
    )

    state = {
        "question": "最近 7 天各计划消耗",
        "rows": [
            {"plan_name": "计划A", "cost": 1200},
            {"plan_name": "计划B", "cost": 900},
        ],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "user_id": "user-pref",
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }
    result = nodes.gen_report_node(state)
    assert "计划A" in result["report"]
    assert fake.user_prompts, "应调用一次模型"
    assert "以后回答简短点" in fake.user_prompts[0]
    assert "用户长期偏好" in fake.user_prompts[0]


def test_report_prompt_is_not_rigid_template(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "_eval_fast", lambda: False)
    monkeypatch.setattr(nodes, "_resolve_thinking", lambda state: ("fast", "测试"))
    monkeypatch.setattr(nodes, "_answer_shape", lambda state: "summary")
    monkeypatch.setattr(nodes, "_shape_brief", lambda shape, state: "推荐形态：整体复盘")
    monkeypatch.setattr(nodes, "_report_visible_limit", lambda state: 20)
    monkeypatch.setattr(nodes, "_data_scope_note", lambda state: "全量 2 行")
    monkeypatch.setattr(nodes, "_field_legend", lambda columns: "cost=消耗（元）")
    monkeypatch.setattr(nodes, "_previous_answer_opening", lambda state: "")
    monkeypatch.setattr(nodes.baseline_store, "account_baseline_note", lambda *a, **k: "无")
    monkeypatch.setattr(nodes.knowledge, "select_knowledge", lambda question: [])
    monkeypatch.setattr(nodes.feedback_store, "prompt_sections", lambda question: ("", ""))
    monkeypatch.setattr(nodes.memory_store, "preference_prompt", lambda *a, **k: "")
    state = {
        "question": "这周整体投放情况怎么样",
        "rows": [{"plan_name": "计划A", "cost": 1200}, {"plan_name": "计划B", "cost": 900}],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }
    nodes.gen_report_node(state)
    prompt = fake.user_prompts[0]
    assert "不是固定句式" in prompt
    assert "模板填空" in prompt
    assert "约 150-280 字" not in prompt
    assert fake.kwargs.get("temperature", 0) > 0
