from __future__ import annotations

import json

from app.core import answer_cache, nodes, quality


class FakeLLM:
    available = True
    last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    last_call_model = {"model": "fake", "name": "fake"}
    last_meta: dict = {}

    def __init__(self) -> None:
        self.user_prompts: list[str] = []

    def chat(self, *, system: str, user: str, **kwargs):
        self.user_prompts.append(user)
        return '{"shape":"summary","answer":"近 7 天消耗合计 2100 元，计划A 与计划B 均正常。","suggestions":[]}'


def _patch_report_env(monkeypatch):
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
    monkeypatch.setattr(nodes.memory_store, "preference_prompt", lambda user_id, **kw: "")
    return fake


def _state(cost_b: int = 900) -> dict:
    return {
        "question": "最近 7 天各计划消耗",
        "rows": [
            {"plan_name": "计划A", "cost": 1200},
            {"plan_name": "计划B", "cost": cost_b},
        ],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "user_id": "user-cache",
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }


def test_normalize_question_strips_politeness_and_punctuation():
    assert answer_cache.normalize_question("帮我看看近7天消耗最高的计划是什么？") == "近7天消耗最高的计划"
    assert answer_cache.normalize_question("请问 近7天消耗最高的计划 呢") == "近7天消耗最高的计划"
    assert answer_cache.normalize_question("") == ""


def test_report_cache_hit_and_invalidation(monkeypatch):
    answer_cache.clear()
    fake = _patch_report_env(monkeypatch)
    first = nodes.gen_report_node(_state())
    assert fake.user_prompts, "首次应调用模型"
    assert first["trace"][-1].get("source") == "llm"

    second = nodes.gen_report_node(_state())
    assert len(fake.user_prompts) == 1, "同问句同数据第二次应命中缓存，不再调用模型"
    assert second["trace"][-1].get("source") == "cache"
    assert second["report"] == first["report"]

    # 换一种客气说法：归一化后等价，仍命中缓存
    third_state = _state()
    third_state["question"] = "帮我看看近7天各计划消耗是什么"
    third = nodes.gen_report_node(third_state)
    assert len(fake.user_prompts) == 1
    assert third["trace"][-1].get("source") == "cache"

    # 数据变了：指纹变化，必须重新调用模型
    nodes.gen_report_node(_state(cost_b=950))
    assert len(fake.user_prompts) == 2
    answer_cache.clear()


def test_categorize_reason():
    assert quality.categorize_reason("") == "none"
    assert quality.categorize_reason("数字不对，消耗算错了") == "accuracy"
    assert quality.categorize_reason("答非所问") == "relevance"
    assert quality.categorize_reason("太长了看不动") == "verbose"
    assert quality.categorize_reason("建议太空泛，没有可执行的") == "vague"
    assert quality.categorize_reason("感觉像模板，排版也乱") == "format"
    assert quality.categorize_reason("等太久了太慢") == "slow"
    assert quality.categorize_reason("其他奇怪的问题") == "other"


def test_quality_report_aggregates_trace_logs(tmp_path, monkeypatch):
    log_file = tmp_path / "trace-20261217.jsonl"
    records = [
        {
            "request_id": "req-1",
            "latency_ms": 1000,
            "retry_count": 1,
            "answer_shape": "lookup",
            "trace": [
                {"node": "gen_sql", "elapsed_ms": 100, "status": "success"},
                {"node": "vision_recheck", "elapsed_ms": 200, "status": "success",
                 "triggered": 1, "updated": 1, "reused": 0,
                 "tokens": {"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180}},
                {"node": "gen_report", "elapsed_ms": 700, "status": "success", "source": "llm"},
            ],
        },
        {
            "request_id": "req-2",
            "latency_ms": 3000,
            "retry_count": 0,
            "answer_shape": "overview",
            "trace": [
                {"node": "gen_report", "elapsed_ms": 100, "status": "skipped", "source": "template",
                 "note": "LLM 日报生成失败，模板降级"},
                {"node": "vision_recheck", "elapsed_ms": 100, "status": "failed",
                 "triggered": 1, "updated": 0, "failed": 1, "reused": 0,
                 "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}},
            ],
        },
        {
            "request_id": "req-3",
            "latency_ms": 500,
            "retry_count": 0,
            "answer_shape": "lookup",
            "trace": [
                {"node": "gen_report", "elapsed_ms": 5, "status": "skipped", "source": "template",
                 "note": "评估快速模式：跳过 LLM 日报生成"},
            ],
        },
        {
            "request_id": "req-4",
            "latency_ms": 200,
            "retry_count": 0,
            "answer_shape": "lookup",
            "trace": [{"node": "gen_report", "elapsed_ms": 3, "status": "success", "source": "cache"}],
        },
    ]
    log_file.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in records), encoding="utf-8")
    monkeypatch.setattr(quality, "_trace_files", lambda days: [log_file])
    monkeypatch.setattr(
        quality,
        "_feedback_metrics",
        lambda days: {"enabled": True, "good": 2, "bad": 1, "total": 3, "reasons": [], "recent_bad": []},
    )
    report = quality.quality_report(days=7)
    trace = report["trace"]
    assert trace["turns"] == 4
    assert trace["fallback_count"] == 1
    assert trace["eval_fast_count"] == 1
    assert trace["cache_hits"] == 1
    assert trace["retry_count"] == 1
    assert trace["p95_ms"] == 3000
    assert trace["shapes"]["lookup"] == 3
    node_map = {item["node"]: item for item in trace["nodes"]}
    assert node_map["gen_report"]["count"] == 4
    vision = trace["vision_recheck"]
    assert vision["count"] == 2
    assert vision["triggered"] == 2
    assert vision["updated"] == 1
    assert vision["failure_count"] == 1
    assert vision["failure_rate"] == 0.5
    assert vision["avg_ms"] == 150.0
    assert vision["avg_tokens"] == 90.0

    detail = quality.trace_detail("req-2")
    assert detail["found"] is True
    assert detail["fallback"] is True
    assert detail["trace"][0]["node"] == "gen_report"
    assert quality.trace_detail("missing")["found"] is False
