from app.core import followups, graph


def test_follow_up_varies_by_question():
    creative = followups.build("素材点击率一直上不去，怎么优化")
    assert "素材、定向还是转化链路" in creative["prompt"]
    assert [item["label"] for item in creative["suggestions"]] == [
        "素材点击率排名",
        "低点击率素材",
        "素材线索成本对比",
    ]

    channel = followups.build("抖音和小红书哪个渠道更划算")
    assert "渠道差距" in channel["prompt"]
    assert "渠道线索成本" in [item["label"] for item in channel["suggestions"]]


def test_follow_up_uses_actual_anomaly_object():
    payload = followups.build(
        "继续",
        anomalies=[{"object": "抖音-线索-03", "metric_name": "线索成本"}],
    )
    assert "抖音-线索-03" in payload["prompt"]
    assert "线索成本" in payload["prompt"]
    assert payload["suggestions"][0]["question"].startswith("抖音-线索-03 ")


def test_follow_up_does_not_force_non_marketing_questions():
    assert followups.build("今天杭州天气怎么样", report="今天多云。") == {
        "prompt": "",
        "suggestions": [],
    }
    assert followups.build("你好") == {"prompt": "", "suggestions": []}


def test_public_response_exposes_contextual_follow_up():
    response = graph.public_response(
        {
            "request_id": "req-1",
            "question": "素材点击率一直上不去，怎么优化",
            "intent": "in_scope",
            "report": "先检查素材前 3 秒和定向人群。",
            "columns": [],
            "rows": [],
        }
    )
    assert response["follow_up"] == "需要我基于你账户的实际数据进一步定位是素材、定向还是转化链路的问题吗？"
    assert len(response["suggestions"]) == 3


def test_context_follow_up_uses_real_range_and_top_objects():
    payload = followups.build(
        "上周各计划的消耗和线索成本",
        report="计划A 消耗最高。",
        rows=[
            {"plan_name": "计划A", "cost": 1200, "leads": 30},
            {"plan_name": "计划B", "cost": 900, "leads": 18},
        ],
        columns=["plan_name", "cost", "leads"],
        date_start="2026-12-01",
        date_end="2026-12-07",
        answer_shape="rank",
    )
    questions = [item["question"] for item in payload["suggestions"]]
    assert len(questions) == 3
    assert all("2026-12-01 到 2026-12-07" in q for q in questions)
    assert any("计划A" in q and "计划B" in q for q in questions)
    assert any("计划A" in q and "素材" in q for q in questions)
    assert "计划A" in payload["prompt"]

    # rank 结果的追问不走固定的「最近 7 天」模板
    assert all("最近 7 天" not in q for q in questions)

    trend = followups.build(
        "最近一周消耗趋势",
        report="整体下降。",
        rows=[{"channel": "抖音"}, {"channel": "快手"}],
        columns=["channel"],
        date_start="2026-12-01",
        date_end="2026-12-07",
        answer_shape="trend",
    )
    assert any("按天" in item["question"] for item in trend["suggestions"])


def test_public_response_passes_result_context_to_follow_up():
    response = graph.public_response(
        {
            "request_id": "req-ctx",
            "question": "上周各计划的消耗是多少",
            "intent": "in_scope",
            "report": "计划A 消耗最高。",
            "columns": ["plan_name", "cost"],
            "rows": [{"plan_name": "计划A", "cost": 1200}, {"plan_name": "计划B", "cost": 900}],
            "date_start": "2026-12-01",
            "date_end": "2026-12-07",
            "answer_shape": "rank",
        }
    )
    joined = " | ".join(item["question"] for item in response["suggestions"])
    assert "2026-12-01 到 2026-12-07" in joined
    assert "计划A" in joined


def test_follow_up_changes_with_report_time_and_subject():
    base = followups.build("转化率一直上不去，怎么优化")
    channel_ctx = followups.build(
        "昨天抖音转化率一直上不去，怎么优化",
        report="抖音整体转化率 1.1%，其中计划A 有消耗但没有线索。",
    )
    base_questions = [item["question"] for item in base["suggestions"]]
    ctx_questions = [item["question"] for item in channel_ctx["suggestions"]]
    assert ctx_questions != base_questions
    assert all("昨天" in q for q in ctx_questions)
    assert any("抖音" in q for q in ctx_questions)
    assert any("抖音" in item["label"] for item in channel_ctx["suggestions"])

    # 同一句提问，回答里换成具体计划后，推荐问题必须跟着换对象
    plan_ctx = followups.build(
        "昨天抖音转化率一直上不去，怎么优化",
        report="计划A 转化率最低，建议先检查计划A 的落地页。",
    )
    plan_questions = [item["question"] for item in plan_ctx["suggestions"]]
    assert plan_questions != ctx_questions
    assert any("计划A" in q for q in plan_questions)
    assert any("计划A" in item["label"] for item in plan_ctx["suggestions"])

    # 没有具体对象时，回答里的诊断方向也会改变下一步建议
    diagnose = followups.build("转化率一直上不去", report="落地页和表单流失严重，建议先检查落地页。")
    assert [item["label"] for item in diagnose["suggestions"]] != [
        item["label"] for item in base["suggestions"]
    ]
    assert any("落地页" in item["question"] for item in diagnose["suggestions"])


def test_public_response_keeps_follow_up_for_direct_lookup():
    response = graph.public_response(
        {
            "request_id": "req-lookup",
            "question": "整体 最近 7 天的转化率和线索成本",
            "intent": "in_scope",
            "answer_shape": "lookup",
            "direct_answer": True,
            "report": "最近 7 天整体转化率 2.14%、线索成本 118.86 元。",
            "rows": [{"cvr": 0.0214, "cpl": 118.86}],
            "columns": ["cvr", "cpl"],
            "date_start": "2026-12-11",
            "date_end": "2026-12-17",
        }
    )
    assert response["follow_up"]
    assert response["suggestions"]
    assert all("2026-12-11 到 2026-12-17" in item["question"] for item in response["suggestions"])
