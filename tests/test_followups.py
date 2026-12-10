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
