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


def _patch_report_env(monkeypatch):
    monkeypatch.setattr(nodes.answer_cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(nodes.answer_cache, "put", lambda *a, **k: None)
    monkeypatch.setattr(nodes, "_eval_fast", lambda: False)
    monkeypatch.setattr(nodes, "_resolve_thinking", lambda state: ("fast", "测试"))
    monkeypatch.setattr(nodes, "_answer_shape", lambda state: "rank")
    monkeypatch.setattr(nodes, "_shape_brief", lambda shape, state: "推荐形态：排名盘点")
    monkeypatch.setattr(nodes, "_report_visible_limit", lambda state: 20)
    monkeypatch.setattr(nodes, "_data_scope_note", lambda state: "全量 3 行")
    monkeypatch.setattr(nodes, "_previous_answer_opening", lambda state: "")
    monkeypatch.setattr(nodes.baseline_store, "account_baseline_note", lambda *a, **k: "无")
    monkeypatch.setattr(nodes.knowledge, "select_knowledge", lambda question: [])
    monkeypatch.setattr(nodes.feedback_store, "prompt_sections", lambda question: ("", ""))
    monkeypatch.setattr(nodes.memory_store, "preference_prompt", lambda *a, **k: "")


def _ranking_state():
    return {
        "question": "各计划成交金额排名",
        "rows": [
            {"plan_name": "智能手表", "revenue": 15177},
            {"plan_name": "血糖仪", "revenue": 40168},
            {"plan_name": "血压计", "revenue": 20000},
        ],
        "columns": ["plan_name", "revenue"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }


class SequenceLLM:
    available = True
    last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    last_call_model = {"model": "fake", "name": "fake"}
    last_meta: dict = {}

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.user_prompts: list[str] = []

    def chat(self, *, system: str, user: str, **kwargs):
        self.user_prompts.append(user)
        reply = self.replies[min(len(self.user_prompts) - 1, len(self.replies) - 1)]
        return reply


def test_report_prompt_contains_deterministic_ranking_reference(monkeypatch):
    fake = SequenceLLM(
        ['{"shape":"rank","answer":"成交金额最高的是血糖仪 40,168 元，其次血压计 20,000 元。","suggestions":[]}']
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    _patch_report_env(monkeypatch)
    result = nodes.gen_report_node(_ranking_state())
    assert "系统计算的数值排名参考" in fake.user_prompts[0]
    assert "最高 血糖仪" in fake.user_prompts[0]
    assert "其次 血压计" in fake.user_prompts[0]
    assert len(fake.user_prompts) == 1
    assert "40,168" in result["report"]


def test_report_retries_when_ranking_numbers_contradict(monkeypatch):
    fake = SequenceLLM(
        [
            '{"shape":"rank","answer":"成交金额最高的是智能手表 15,177 元，其次血糖仪 40,168 元。","suggestions":[]}',
            '{"shape":"rank","answer":"成交金额最高的是血糖仪 40,168 元，其次血压计 20,000 元。","suggestions":[]}',
        ]
    )
    monkeypatch.setattr(nodes, "llm_client", fake)
    _patch_report_env(monkeypatch)
    result = nodes.gen_report_node(_ranking_state())
    assert len(fake.user_prompts) == 2
    assert "数值排序矛盾" in fake.user_prompts[1]
    assert "最高的是血糖仪" in result["report"]
    assert result["trace"][-1]["status"] == "success"


def test_report_falls_back_to_template_when_ranking_stays_contradictory(monkeypatch):
    bad = '{"shape":"rank","answer":"成交金额最高的是智能手表 15,177 元，其次血糖仪 40,168 元。","suggestions":[]}'
    fake = SequenceLLM([bad, bad])
    monkeypatch.setattr(nodes, "llm_client", fake)
    _patch_report_env(monkeypatch)
    result = nodes.gen_report_node(_ranking_state())
    assert len(fake.user_prompts) == 2
    assert result["trace"][-1]["source"] == "template"
    assert "仍矛盾" in result["trace"][-1]["note"]
    assert "血糖仪：成交金额 4.0 万元" in result["report"]
    assert "最高的是智能手表" not in result["report"]
