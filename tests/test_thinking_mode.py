"""深度思考模式：请求级开关、状态透出、建议依据拼装。"""

from app.core.graph import _initial_state
from app.core.nodes import _attach_evidence, _resolve_thinking, _thinking_kwargs
from app.main import ChatRequest

ANOMALIES = [
    {
        "metric": "cpl",
        "metric_name": "线索成本",
        "object": "抖音-线索-03",
        "value": 4.2,
        "threshold": 1.2,
        "ratio": 2.5,
    },
    {
        "metric": "ctr",
        "metric_name": "点击率",
        "object": "大制作",
        "value": 0.0068,
        "threshold": 0.015,
        "ratio": 2.2,
    },
]


def test_thinking_kwargs_only_in_deep_mode():
    # 快速显式关闭思考，避免模型档位默认开启时把「快速」变得很慢
    assert _thinking_kwargs({"thinking_mode": "deep"}) == {"thinking": "enabled"}
    assert _thinking_kwargs({"thinking_mode": "fast"}) == {"thinking": "disabled"}
    assert _thinking_kwargs({}) == {"thinking": "disabled"}
    assert _thinking_kwargs({"thinking_mode": "fast"}, "deep") == {"thinking": "enabled"}


def test_initial_state_normalizes_thinking_mode():
    assert _initial_state("q", "r", None)["thinking_mode"] == "fast"
    assert _initial_state("q", "r", None, thinking_mode="deep")["thinking_mode"] == "deep"
    assert _initial_state("q", "r", None, thinking_mode="DEEP")["thinking_mode"] == "deep"
    assert _initial_state("q", "r", None, thinking_mode="auto")["thinking_mode"] == "auto"
    assert _initial_state("q", "r", None, thinking_mode="turbo")["thinking_mode"] == "fast"


def test_resolve_thinking_explicit_modes():
    assert _resolve_thinking({"thinking_mode": "deep"})[0] == "deep"
    assert _resolve_thinking({"thinking_mode": "fast"})[0] == "fast"
    assert _resolve_thinking({})[0] == "fast"


def test_resolve_thinking_auto_promotes_hard_question():
    state = {
        "thinking_mode": "auto",
        "question": "最近 7 天哪个计划线索成本异常，为什么上涨",
        "anomalies": ANOMALIES,
    }
    resolved, reason = _resolve_thinking(state)
    assert resolved == "deep"
    assert "归因" in reason and "异常" in reason


def test_resolve_thinking_auto_keeps_simple_query_fast():
    state = {
        "thinking_mode": "auto",
        "question": "最近 7 天消耗",
        "anomalies": [],
        "rows": [{"plan_name": "A", "cost": 1}],
    }
    resolved, reason = _resolve_thinking(state)
    assert resolved == "fast"
    assert reason


def test_chat_request_accepts_thinking_mode():
    assert ChatRequest(question="q").thinking_mode == "fast"
    assert ChatRequest(question="q", thinking_mode="deep").thinking_mode == "deep"


def test_attach_evidence_replaces_model_numbers():
    # 模型自算的依据不可信，必须换成本轮真实数值
    text = _attach_evidence("收缩该计划预算并分散时段（依据：CPL 999 元，10 倍）", ANOMALIES)
    assert "999" not in text
    assert "10 倍" not in text
    assert "线索成本 4.20元" in text
    assert "阈值 1.20元" in text
    assert text.endswith("。")


def test_attach_evidence_matches_action_metric():
    # 动作指向素材，就用点击率那条异常做依据
    text = _attach_evidence("更换素材封面后小预算测试", ANOMALIES)
    assert "点击率 0.68%" in text
    assert "线索成本" not in text


def test_attach_evidence_prefers_named_object():
    text = _attach_evidence("复核 大制作 的投放设置", ANOMALIES)
    assert "点击率" in text


def test_attach_evidence_without_anomaly_is_explicit():
    text = _attach_evidence("保持当前投放节奏", [])
    assert "本轮规则检测未发现越界指标" in text


def test_attach_evidence_falls_back_to_row_numbers():
    # 无异常时用建议点名对象在结果里的真实数值，而不是空话
    rows = [{"plan_name": "抖音-线索-03", "cost": 1368200, "leads": 3474}]
    text = _attach_evidence("拆解 抖音-线索-03 的素材与定向", [], rows)
    assert "消耗 1,368,200 元" in text
    assert "线索 3474 条" in text
    assert "未发现越界" not in text
