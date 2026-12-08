"""JSON 容错解析测试：模型输出被截断时尽量抢救可用字段。"""

import pytest

from app.core.llm import extract_json_any


def test_extracts_sql_when_reason_truncated():
    raw = '{"sql": "SELECT 1 FROM ad_stat", "reason": "说明文字被截断'
    data = extract_json_any(raw)
    assert data["sql"] == "SELECT 1 FROM ad_stat"


def test_extracts_answer_when_truncated():
    raw = '```json\n{"answer": "上周消耗最高的是抖音'
    data = extract_json_any(raw)
    assert data["answer"] == "上周消耗最高的是抖音"


def test_extracts_partial_suggestions():
    raw = '{"answer": "ok", "suggestions": ["建议一", "建议二", "建议三'
    data = extract_json_any(raw)
    assert data["suggestions"] == ["建议一", "建议二"]


def test_unclosed_sql_is_not_used():
    raw = '{"sql": "SELECT plan_name FROM ad_stat WHERE'
    with pytest.raises(ValueError):
        extract_json_any(raw)


def test_complete_json_still_works():
    raw = '{"sql": "SELECT 1", "reason": "ok"}'
    assert extract_json_any(raw)["sql"] == "SELECT 1"


def test_invalid_text_raises():
    with pytest.raises(ValueError):
        extract_json_any("no json here")
