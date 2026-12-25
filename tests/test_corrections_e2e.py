"""真实模型端到端冒烟测试（默认跳过）。

运行方式：
    CORRECTION_E2E=1 .\\.venv\\Scripts\\python.exe -m pytest -q tests/test_corrections_e2e.py

验证内容：同一份数据、同一个报告节点，未启用纠错规则与启用规则时，真实 LLM 的回答表现差异。
隔离说明：强制使用进程内纠错规则库并关闭缓存/长期记忆/知识检索，不写 MySQL。
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("CORRECTION_E2E", "").strip().lower() not in {"1", "true", "yes"},
    reason="设置 CORRECTION_E2E=1 后运行真实模型纠错端到端验证",
)


def _report_state() -> dict:
    return {
        "question": "最近 7 天各计划消耗情况怎么样？",
        "rows": [
            {"plan_name": "计划A", "cost": 1200},
            {"plan_name": "计划B", "cost": 900},
        ],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }


def test_real_llm_applies_injected_correction_rule(monkeypatch):
    from app.core import corrections, nodes
    from app.core.llm import llm_client

    if not llm_client.available:
        pytest.skip("当前环境未配置可用模型")

    monkeypatch.setattr(corrections, "_ensure_table", lambda: False)
    corrections.clear()
    try:
        monkeypatch.setattr(nodes, "_eval_fast", lambda: False)
        monkeypatch.setattr(nodes, "_resolve_thinking", lambda state: ("fast", "e2e"))
        monkeypatch.setattr(nodes, "_answer_shape", lambda state: "summary")
        monkeypatch.setattr(nodes, "_shape_brief", lambda shape, state: "推荐形态：整体复盘")
        monkeypatch.setattr(nodes, "_report_visible_limit", lambda state: 20)
        monkeypatch.setattr(nodes, "_data_scope_note", lambda state: "全量 2 行")
        monkeypatch.setattr(nodes, "_field_legend", lambda columns: "cost=消耗（元）")
        monkeypatch.setattr(nodes, "_previous_answer_opening", lambda state: "")
        monkeypatch.setattr(nodes, "_current_question", lambda state: state.get("question", ""))
        monkeypatch.setattr(nodes.baseline_store, "account_baseline_note", lambda *a, **k: "无")
        monkeypatch.setattr(nodes.knowledge, "select_knowledge", lambda question: [])
        monkeypatch.setattr(nodes.feedback_store, "prompt_sections", lambda question: ("", ""))
        monkeypatch.setattr(nodes.memory_store, "preference_prompt", lambda *a, **k: "")
        monkeypatch.setattr(nodes.answer_cache, "get", lambda *a, **k: None)
        monkeypatch.setattr(nodes.answer_cache, "put", lambda *a, **k: None)

        baseline = nodes.gen_report_node(_report_state())
        base_report = str(baseline.get("report") or "")
        assert "纠错已生效" not in base_report

        rule = corrections.create_rule(
            "e2e-user",
            trigger="报告回答格式要求",
            wrong_behavior="开头没有标记且输出了表格",
            correct_behavior=(
                "回答开头必须先写「纠错已生效：」再给结论；"
                "不要使用 Markdown 表格，用纯文本列表"
            ),
            target_node="gen_report",
        )
        assert rule is not None

        corrected = nodes.gen_report_node({**_report_state(), "correction_rules": [rule]})
        report = str(corrected.get("report") or "")
        assert report.startswith("纠错已生效"), report[:120]
        assert not corrections.has_markdown_table(report)
    finally:
        corrections.clear()
