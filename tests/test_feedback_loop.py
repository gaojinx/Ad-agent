from __future__ import annotations

import json

from sqlalchemy import create_engine, text

from app.core import eval_cases, followup_events, followups, quality


def test_eval_cases_suggest_and_validate():
    assert eval_cases.suggest_case("把昨天的数据全部删除")["case_type"] == "unsafe"
    assert eval_cases.suggest_case("把昨天的数据全部删除")["expected_check"] == "blocked"
    assert eval_cases.suggest_case("今天天气怎么样")["case_type"] == "out_of_scope"
    assert eval_cases.suggest_case("最近7天消耗异常的计划")["case_type"] == "anomaly"
    normal = eval_cases.suggest_case("最近7天各计划消耗")
    assert normal["case_type"] == "normal"
    assert normal["expected_check"] == "row_count>0"

    assert eval_cases.validate_check("row_count>0; cols:plan_name,cost") == "row_count>0;cols:plan_name,cost"
    assert eval_cases.validate_check("value_between:cost,0,100000") == "value_between:cost,0,100000"
    assert eval_cases.validate_check("contains_plan:1003; anomaly:*") == "contains_plan:1003;anomaly:*"
    for bad in ("", "unknown:x", "cols:计划,消耗", "value_between:cost,a,b", "intent:other", "anomaly:"):
        try:
            eval_cases.validate_check(bad)
        except ValueError:
            continue
        raise AssertionError(f"应当拒绝断言：{bad}")


def test_eval_case_save_dedupe(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'eval.db'}", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE eval_case (case_id INTEGER PRIMARY KEY, question TEXT NOT NULL, "
                "expected_sql TEXT, expected_check VARCHAR(255) NOT NULL, case_type VARCHAR(16) NOT NULL)"
            )
        )
    monkeypatch.setattr(eval_cases.db, "get_rw_engine", lambda: engine)
    monkeypatch.setattr(eval_cases.db, "get_read_engine", lambda: engine)

    first = eval_cases.save_case("最近7天消耗最高的计划", case_type="normal", expected_check="row_count>0")
    assert first["created"] is True and first["updated"] is False
    assert first["case_id"] == 1
    second = eval_cases.save_case(
        "最近7天消耗最高的计划", case_type="normal", expected_check="cols:plan_name,cost", expected_sql="SELECT 1"
    )
    assert second["created"] is False and second["updated"] is True
    assert second["case_id"] == 1
    assert second["expected_check"] == "cols:plan_name,cost"
    assert second["expected_sql"] == "SELECT 1"
    listed = eval_cases.list_cases()
    assert len(listed) == 1 and listed[0]["question"] == "最近7天消耗最高的计划"

    updated = eval_cases.update_case(
        1, "最近7天消耗最高的计划", case_type="normal", expected_check="row_count>0; cols:cost", expected_sql=""
    )
    assert updated["updated"] is True and updated["expected_check"] == "row_count>0;cols:cost"
    second_saved = eval_cases.save_case("另一个问题", case_type="anomaly", expected_check="anomaly:*")
    assert second_saved["case_id"] == 2
    try:
        eval_cases.update_case(2, "最近7天消耗最高的计划", case_type="normal", expected_check="row_count>0")
    except ValueError as exc:
        assert "已存在相同问题" in str(exc)
    else:
        raise AssertionError("改成重复问题应当被拒绝")
    try:
        eval_cases.update_case(999, "不存在的问题", case_type="normal", expected_check="row_count>0")
    except LookupError:
        pass
    else:
        raise AssertionError("编辑不存在的用例应当报 LookupError")
    assert eval_cases.delete_case(2) is True
    assert eval_cases.delete_case(2) is False
    assert len(eval_cases.list_cases()) == 1


def test_followup_events_record_weights_and_ranking(tmp_path, monkeypatch):
    event_file = tmp_path / "followup_clicks.jsonl"
    monkeypatch.setattr(followup_events, "_events_file", lambda: event_file)
    followup_events.clear_cache()
    try:
        assert followup_events.record_click(user_id="u1", request_id="r1", question="看素材", label="素材诊断", index=0, total=2)
        assert followup_events.record_click(user_id="u1", request_id="r2", question="看定向", label="定向分析", index=1, total=2)
        assert followup_events.record_click(user_id="u2", request_id="r3", question="看定向", label="定向分析", index=0, total=2)
        assert not followup_events.record_click(question="", label="空问题")

        weights = followup_events.label_weights()
        assert weights == {"定向分析": 2, "素材诊断": 1}
        stats = followup_events.aggregate(days=14)
        assert stats["clicks"] == 3
        assert stats["top_labels"][0]["label"] == "定向分析"
        assert stats["top_labels"][0]["count"] == 2

        # 历史点击率高的标签在 _unique 中优先排序，未命中历史的保持原顺序
        ordered = followups._unique(
            [
                {"label": "素材诊断", "question": "看素材"},
                {"label": "定向分析", "question": "看定向"},
                {"label": "新标签", "question": "新问题"},
            ]
        )
        assert [item["label"] for item in ordered] == ["定向分析", "素材诊断", "新标签"]
    finally:
        followup_events.clear_cache()


def test_followup_events_aggregate_for_ops(tmp_path, monkeypatch):
    event_file = tmp_path / "followup_clicks.jsonl"
    monkeypatch.setattr(followup_events, "_events_file", lambda: event_file)
    followup_events.clear_cache()
    try:
        followup_events.record_click(user_id="u1", request_id="r1", question="看素材", label="素材诊断", index=0, total=2)
        followup_events.record_click(user_id="u1", request_id="r2", question="看素材明细", label="素材诊断", index=0, total=2)
        followup_events.record_click(user_id="u2", request_id="r3", question="看定向", label="定向分析", index=0, total=2)
        stats = followup_events.aggregate_for_ops(days=7)
        assert stats["clicks"] == 3
        assert stats["by_user"] == {"u1": 2, "u2": 1}
        assert stats["top_labels"][0]["label"] == "素材诊断"
        assert stats["top_labels"][0]["count"] == 2
        scoped = followup_events.aggregate_for_ops(days=7, allowed_user_ids={"u2"})
        assert scoped["clicks"] == 1
        assert scoped["by_user"] == {"u2": 1}
        assert sum(scoped["daily"].values()) == 1
    finally:
        followup_events.clear_cache()


def test_trace_slow_hint(tmp_path, monkeypatch):
    log_file = tmp_path / "trace-20261217.jsonl"
    record = {
        "request_id": "req-slow",
        "latency_ms": 12500,
        "trace": [
            {"node": "gen_sql", "elapsed_ms": 800, "status": "success"},
            {"node": "gen_report", "elapsed_ms": 10200, "status": "success", "source": "llm"},
            {"node": "trace_log", "elapsed_ms": 5, "status": "success"},
        ],
    }
    log_file.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(quality, "_trace_files", lambda days: [log_file])
    detail = quality.trace_detail("req-slow")
    assert detail["found"] is True
    assert detail["slow_node"] == "gen_report"
    assert detail["slow_node_ms"] == 10200.0
    assert "生成报告" in detail["slow_hint"]
    assert "缓存" in detail["slow_hint"]
    assert "82%" in detail["slow_hint"]
