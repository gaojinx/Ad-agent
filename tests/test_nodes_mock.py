import json
import re
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.core import nodes
from app.core.graph import run_agent
from app.core.sql_guard import validate_sql


class FakeLLM:
    available = False
    last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def chat(self, *args, **kwargs):
        raise RuntimeError("LLM disabled in tests")


@pytest.fixture(autouse=True)
def disable_external_services(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())
    monkeypatch.setattr(nodes.db, "fetch_schema_columns", lambda: None)
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: ([], []),
    )
    monkeypatch.setattr(
        nodes.meta_store,
        "search_meta",
        lambda question, top_k=None, engine=None: ["[表] ad_stat：投放日统计事实表"],
    )
    nodes.reset_schema_cache()
    nodes.reset_date_cache()
    yield
    nodes.reset_schema_cache()
    nodes.reset_date_cache()


def test_intent_keyword_fallback():
    assert nodes.intent_node({"question": "把 ad_stat 表删了", "trace": []})["intent"] == "unsafe"
    assert nodes.intent_node({"question": "今天杭州天气怎么样", "trace": []})["intent"] == "out_of_scope"
    assert (
        nodes.intent_node({"question": "最近有什么好看的电影", "trace": []})["intent"]
        == "out_of_scope"
    )
    assert nodes.intent_node({"question": "最近7天各计划消耗", "trace": []})["intent"] == "in_scope"


def test_trace_log_writes_required_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(
        nodes,
        "get_settings",
        lambda: SimpleNamespace(llm_model="test-model", log_dir=str(tmp_path)),
    )
    monkeypatch.setattr(
        "app.core.observability.send_langfuse_trace", lambda record: False
    )
    state = {
        "request_id": "req-1",
        "question": "上周消耗",
        "intent": "in_scope",
        "sql": "SELECT 1",
        "sql_valid": True,
        "validate_msg": "",
        "retry_count": 1,
        "rows": [{"x": 1}],
        "anomalies": [],
        "started_at": time.time() - 0.05,
        "trace": [],
    }

    nodes.trace_log_node(state)

    path = next(tmp_path.glob("trace-*.jsonl"))
    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record["request_id"] == "req-1"
    assert record["validate_result"] == {"ok": True, "message": ""}
    assert record["latency_ms"] >= 0
    assert record["row_count"] == 1


def test_missing_channel_dimension_requests_retry():
    state = {
        "question": "上周抖音渠道的消耗和线索成本",
        "rows": [{"cost": 100, "cpl": 50}],
        "columns": ["cost", "cpl"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is False
    assert "channel" in result["validate_msg"]
    assert result["trace"][-1]["status"] == "failed"


def test_anomaly_question_missing_metric_requests_retry():
    state = {
        "question": "最近7天有没有点击率异常的计划",
        "rows": [{"plan_name": "抖音-线索-01", "cost": 100}],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is False
    assert "ctr" in result["validate_msg"]
    assert result["retry_count"] == 1


def test_anomaly_question_with_metric_passes():
    rows = [
        {
            "stat_date": f"2026-12-0{day}",
            "plan_id": 1005,
            "plan_name": "快手-线索-01",
            "ctr": 0.005,
            "cost": 100,
            "leads": 2,
        }
        for day in (1, 2, 3)
    ]
    state = {
        "question": "最近7天有没有点击率异常的计划",
        "rows": rows,
        "columns": ["stat_date", "plan_id", "plan_name", "ctr", "cost", "leads"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is True


def test_fallback_total_and_zero_leads_templates():
    total_sql, _ = nodes._fallback_sql("最近7天总消耗是多少")
    assert "SUM(s.cost)" in total_sql
    assert "GROUP BY" not in total_sql
    zero_sql, _ = nodes._fallback_sql("最近7天零线索计划")
    assert "HAVING SUM(s.leads) = 0" in zero_sql
    for sql in (total_sql, zero_sql):
        result = validate_sql(sql, known_columns=nodes._known_columns())
        assert result.ok, result.message


def test_anomaly_question_not_misread_as_zero_leads():
    # “有没有线索成本异常”含子串“没有线索”，必须走计划全量而不是零线索筛选
    for question in ("昨天有没有线索成本异常的计划", "最近7天有没有转化率异常的计划"):
        sql, _ = nodes._fallback_sql(question)
        assert "HAVING SUM(s.leads) = 0" not in sql
        assert "GROUP BY p.plan_id" in sql
        assert "AS cpl" in sql and "AS cvr" in sql


def test_period_changes_compare_previous_period(monkeypatch):
    monkeypatch.setattr(
        nodes, "_resolve_range", lambda question: (date(2026, 12, 1), date(2026, 12, 7))
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            [],
            [{"plan_id": 1001, "plan_name": "抖音-线索-01", "cost": 50.0, "leads": 5}],
        ),
    )
    state = {
        "question": "最近7天各计划消耗",
        "sql": (
            "SELECT plan_id, plan_name, cost, leads FROM ad_stat "
            "WHERE stat_date BETWEEN '2026-12-01' AND '2026-12-07'"
        ),
        "columns": ["plan_id", "plan_name", "cost", "leads"],
        "rows": [{"plan_id": 1001, "plan_name": "抖音-线索-01", "cost": 100.0, "leads": 10}],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["period_changes"]
    assert any(item["metric"] == "cost" for item in result["period_changes"])
    assert "环比" in nodes._fallback_report({**state, **result})


def test_anomaly_probe_uses_deterministic_query(monkeypatch):
    monkeypatch.setattr(
        nodes, "_resolve_range", lambda question: (date(2026, 12, 7), date(2026, 12, 7))
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_id", "plan_name", "cost", "leads", "cpl"],
            [
                {
                    "plan_id": 1003,
                    "plan_name": "抖音-线索-03",
                    "cost": 150.0,
                    "leads": 1,
                    "cpl": 150.0,
                }
            ],
        ),
    )
    state = {
        "question": "昨天有没有线索成本异常的计划",
        "rows": [],
        "columns": [],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["rows"]
    assert any(item["metric"] == "cpl" for item in result["anomalies"])


def test_gen_sql_template_passes_guard():
    state = {"question": "上周各计划消耗和线索成本", "trace": [], "retry_count": 0}
    result = nodes.gen_sql_node(state)
    assert "SELECT" in result["sql"].upper()
    guard = validate_sql(result["sql"], known_columns=nodes._known_columns())
    assert guard.ok, guard.message


def test_gen_sql_channel_filter():
    state = {"question": "最近7天抖音渠道的消耗", "trace": [], "retry_count": 0}
    result = nodes.gen_sql_node(state)
    assert "p.channel = 'douyin'" in result["sql"]


def test_graph_end_to_end_with_mock_db(monkeypatch):
    rows = [
        {
            "plan_id": 1001,
            "plan_name": "抖音-线索-01",
            "channel": "douyin",
            "cost": 1500.0,
            "impression": 50000,
            "click": 1000,
            "leads": 10,
            "conversion": 50,
            "revenue": 2000.0,
            "cpl": 150.0,
            "ctr": 0.02,
            "cvr": 0.05,
            "cpm": 30.0,
            "roi": 1.33,
        }
    ]
    columns = list(rows[0])
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (columns, rows),
    )

    result = run_agent("上周各计划消耗和线索成本")

    assert result["intent"] == "in_scope"
    assert result["sql_valid"] is True
    assert len(result["rows"]) == 1
    assert result["report"].startswith("**回答**")
    assert "核心数据" not in result["report"]
    executed_nodes = [item["node"] for item in result["trace"]]
    assert "validate_sql" in executed_nodes
    assert "execute_sql" in executed_nodes
    assert "gen_report" in executed_nodes


def test_graph_rejects_unsafe_question():
    result = run_agent("把 ad_stat 表删了")
    assert result["intent"] == "unsafe"
    assert "拦截" in result["report"]
    executed_nodes = [item["node"] for item in result["trace"]]
    assert "execute_sql" not in executed_nodes


def test_graph_empty_result(monkeypatch):
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (["plan_name", "cost", "leads", "cpl"], []),
    )
    result = run_agent("上周各计划消耗和线索成本")
    assert "未查询到" in result["report"]


def test_empty_question_raises():
    with pytest.raises(ValueError):
        run_agent("  ")


def test_fallback_report_without_leads_column():
    report = nodes._fallback_report(
        {
            "rows": [{"channel": "douyin", "cost": 100.0, "cpl": 10.0}],
            "columns": ["channel", "cost", "cpl"],
            "anomalies": [],
        }
    )
    assert "0 条线索" not in report
    assert "消耗 100 元" in report


def test_multiturn_followup(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_name", "cost"],
            [{"plan_name": "快手-01", "cost": 100.0}],
        ),
    )

    first = run_agent("最近7天抖音的消耗", session_id="mt-1")
    second = run_agent("那快手呢", session_id="mt-1")

    assert first["intent"] == "in_scope"
    assert second["intent"] == "in_scope"
    assert "kuaishou" in second["sql"]


def test_followup_uses_current_turn_time(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: ([], [])
    )

    run_agent("最近7天抖音的消耗", session_id="mt-2")
    second = run_agent("那最近30天呢", session_id="mt-2")

    expected_start = (date.today() - timedelta(days=29)).isoformat()
    assert expected_start in second["sql"]
    # 追问未带渠道，沿用上一轮宾语
    assert "douyin" in second["sql"]


def test_threshold_filter_not_treated_as_anomaly():
    assert nodes._anomaly_requirements("上周消耗高于 5000 的计划") is None
    assert nodes._anomaly_requirements("上周消耗低于 100 的计划") is None
    assert nodes._anomaly_requirements("上周有没有消耗异常的计划") is not None

    state = {
        "question": "上周消耗高于 5000 的计划",
        "original_question": "上周消耗高于 5000 的计划",
        "rows": [{"plan_name": "抖音-01", "cost": 6000.0}],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is True
    assert "rows" not in result


def test_anomaly_probe_merges_anomalies_only(monkeypatch):
    monkeypatch.setattr(
        nodes, "_period_changes", lambda state: [{"metric": "cost"}]
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_id", "plan_name", "cost", "leads", "cpl"],
            [
                {
                    "plan_id": 1003,
                    "plan_name": "抖音-线索-03",
                    "cost": 150.0,
                    "leads": 1,
                    "cpl": 150.0,
                }
            ],
        ),
    )
    user_rows = [{"plan_name": "抖音-线索-03", "cost": 150.0}]
    state = {
        "question": "昨天有没有线索成本异常的计划",
        "original_question": "昨天有没有线索成本异常的计划",
        "rows": user_rows,
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    # 不返回 rows/columns，保留用户结果
    assert "rows" not in result
    assert any(item["metric"] == "cpl" for item in result["anomalies"])
    assert result["period_changes"] == [{"metric": "cost"}]


def test_process_description_is_in_scope():
    questions = (
        "素材更新后点击率有变化吗",
        "预算修改后消耗有没有下降",
        "每个 token 的成本是多少",
        "上周删掉低效素材之后转化率有没有提升",
    )
    for question in questions:
        assert nodes.intent_node({"question": question, "trace": []})["intent"] == (
            "in_scope"
        ), question


def test_extract_user_thresholds_prefers_longest_alias():
    assert nodes._extract_user_thresholds("CPL 超过 200 的计划")["cpl"] == {
        "op": "gt",
        "value": 200.0,
    }
    thresholds = nodes._extract_user_thresholds("线索成本超过 200 的计划")
    assert thresholds == {"cpl": {"op": "gt", "value": 200.0}}
    assert nodes._extract_user_thresholds("CTR 低于 2% 的计划")["ctr"] == {
        "op": "lt",
        "value": 0.02,
    }


def test_fallback_applies_user_threshold_having():
    sql, _ = nodes._fallback_sql("线索成本超过 200 的计划", "线索成本超过 200 的计划")
    assert "HAVING" in sql
    assert "200.0" in sql
    assert "SUM(s.cost) / NULLIF(SUM(s.leads), 0) > 200.0" in sql


def test_fallback_ranking_limits_one_row():
    sql, _ = nodes._fallback_sql("哪个计划昨天消耗最高", "哪个计划昨天消耗最高")
    assert "ORDER BY cost DESC" in sql
    assert "LIMIT 1" in sql


def test_fallback_comparison_returns_guidance():
    sql, reason = nodes._fallback_sql(
        "抖音和快手哪个渠道的线索成本更低", "抖音和快手哪个渠道的线索成本更低"
    )
    assert sql == ""
    assert "对比" in reason


def test_fallback_causal_returns_guidance():
    sql, reason = nodes._fallback_sql("为什么上周转化率下降了", "为什么上周转化率下降了")
    assert sql == ""
    assert "原因分析" in reason


def test_fallback_trend_returns_guidance():
    sql, reason = nodes._fallback_sql("最近7天消耗趋势怎么样", "最近7天消耗趋势怎么样")
    assert sql == ""
    assert "趋势" in reason


def test_public_response_contract(monkeypatch):
    from app.core.graph import _public_anomalies, public_response

    rows = [
        {
            "plan_name": "抖音-线索-01",
            "channel": "douyin",
            "cost": 1500.0,
            "leads": 10,
            "cpl": 150.0,
        }
    ]
    columns = list(rows[0])
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: (columns, rows)
    )

    payload = public_response(run_agent("上周各计划消耗和线索成本"))

    for key in (
        "validate_msg",
        "row_count",
        "truncated",
        "model",
        "created_at",
        "column_meta",
        "trace",
    ):
        assert key in payload
    assert payload["row_count"] == len(payload["rows"]) == 1
    assert payload["column_meta"]
    assert all(item["label"] for item in payload["column_meta"])
    assert all("status" in item and "duration_ms" in item for item in payload["trace"])
    aliased = _public_anomalies(
        [{"metric": "cpl", "metric_name": "线索成本", "deviation": 2.5}]
    )[0]
    assert aliased["metric_label"] == "线索成本"
    assert aliased["ratio"] == 2.5


def test_merged_intent_out_of_scope_uses_scope_message(monkeypatch):
    class MergedLLM:
        available = True
        last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        def chat(self, *args, **kwargs):
            return json.dumps(
                {
                    "intent": "out_of_scope",
                    "intent_reason": "天气与投放无关",
                    "sql": "",
                    "reason": "",
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(nodes, "llm_client", MergedLLM())
    result = run_agent("抖音明天的天气怎么样")

    assert result["intent"] == "out_of_scope"
    assert "不在短视频投放数据分析范围内" in result["report"]
    assert "安全校验" not in result["report"]
    assert "execute_sql" not in [item["node"] for item in result["trace"]]


def test_merged_intent_in_scope_uses_generated_sql(monkeypatch):
    expected = (
        "SELECT SUM(cost) AS cost FROM ad_stat "
        "WHERE stat_date BETWEEN '2026-12-01' AND '2026-12-07'"
    )

    class MergedLLM:
        available = True
        last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        def chat(self, *args, **kwargs):
            return json.dumps(
                {"intent": "in_scope", "intent_reason": "", "sql": expected, "reason": "汇总"},
                ensure_ascii=False,
            )

    monkeypatch.setattr(nodes, "llm_client", MergedLLM())
    result = nodes.gen_sql_node({"question": "上周总消耗是多少", "trace": []})

    assert result["intent"] == "in_scope"
    assert result["sql"] == expected
    assert result["trace"][-1]["status"] == "success"


def test_fallback_report_answers_asked_metric():
    rows = [
        {"plan_id": 1003, "plan_name": "抖音-线索-03", "cost": 1335313.95, "roi": 0.54},
        {"plan_id": 1009, "plan_name": "小红书-线索-09", "cost": 404660.05, "roi": 0.56},
        {"plan_id": 1011, "plan_name": "小红书-线索-11", "cost": 494723.47, "roi": 0.75},
    ]
    report = nodes._fallback_report(
        {
            "question": "上周投产比最差的三个计划是哪些",
            "rows": rows,
            "columns": ["plan_id", "plan_name", "cost", "roi"],
            "anomalies": [],
        }
    )
    # 必须回答问到的指标（投产比），而不是只报消耗
    assert "投产比 0.54" in report
    # 对象列优先计划名，而不是渠道
    assert "抖音-线索-03" in report
    assert "小红书-线索-11" in report


def test_metric_answer_prefers_plan_name_over_channel():
    rows = [{"plan_id": 1003, "plan_name": "抖音-线索-03", "channel": "douyin", "cost": 100.0}]
    answer = nodes._metric_answer(
        rows, ["plan_id", "plan_name", "channel", "cost"], question="各计划消耗"
    )
    assert "抖音-线索-03" in answer
    assert "抖音：" not in answer


def test_metric_answer_formats_ctr_ranking():
    rows = [
        {"plan_id": 1002, "plan_name": "抖音-线索-02", "ctr": 0.0251},
        {"plan_id": 1005, "plan_name": "快手-线索-05", "ctr": 0.008},
    ]
    answer = nodes._metric_answer(
        rows, ["plan_id", "plan_name", "ctr"], question="各计划的点击率排名"
    )
    assert "点击率 2.51%" in answer
    assert "抖音-线索-02" in answer


def test_metric_answer_compare_two_objects_gives_diff():
    rows = [
        {"channel": "kuaishou", "cpl": 70.55},
        {"channel": "douyin", "cpl": 125.05},
    ]
    answer = nodes._metric_answer(
        rows, ["channel", "cpl"], question="抖音和快手上周线索成本谁更低，差多少"
    )
    assert "快手" in answer and "抖音" in answer
    assert "相差 54.50元" in answer


def test_gen_sql_inherits_previous_range_for_followup():
    state = {
        "question": "抖音里面呢",
        "original_question": "抖音里面呢",
        "inherited_date_range": ["2026-11-30", "2026-12-06"],
        "trace": [],
        "retry_count": 0,
    }
    result = nodes.gen_sql_node(state)
    assert "2026-11-30" in result["sql"]
    assert "2026-12-06" in result["sql"]
    assert "douyin" in result["sql"]
    assert result["time_matched"] is True
    assert result["date_start"] == "2026-11-30"
    assert result["date_end"] == "2026-12-06"


def test_gen_sql_own_time_wins_over_inherited():
    state = {
        "question": "那最近30天呢",
        "original_question": "那最近30天呢",
        "inherited_date_range": ["2026-11-30", "2026-12-06"],
        "trace": [],
        "retry_count": 0,
    }
    result = nodes.gen_sql_node(state)
    assert "2026-11-30" not in result["sql"]
    expected_start = (date.today() - timedelta(days=29)).isoformat()
    assert expected_start in result["sql"]


def test_followup_inherits_previous_time_range(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: ([], [])
    )

    first = run_agent("上周投产比最差的三个计划是哪些", session_id="mt-inherit")
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", first["sql"])
    assert len(dates) == 2
    second = run_agent("抖音里面呢", session_id="mt-inherit")
    # 追问未带时间：继承上一轮的上周区间，而不是退回最近 7 天
    assert dates[0] in second["sql"]
    assert dates[1] in second["sql"]
    assert second["date_start"] == dates[0]
    assert "douyin" in second["sql"]
