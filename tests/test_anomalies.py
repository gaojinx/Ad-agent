from app.core.anomalies import detect_anomalies


def test_high_cpl_detected():
    rows = [{"plan_name": "抖音-01", "cost": 1500, "leads": 10, "click": 1000, "impression": 50000}]
    anomalies = detect_anomalies(rows)
    assert any(item["metric"] == "cpl" and item["object"] == "抖音-01" for item in anomalies)


def test_low_ctr_detected():
    rows = [{"plan_name": "快手-01", "cost": 100, "leads": 5, "click": 100, "impression": 50000}]
    anomalies = detect_anomalies(rows)
    assert any(item["metric"] == "ctr" for item in anomalies)


def test_zero_leads_with_cost_detected():
    rows = [{"plan_name": "测试计划", "cost": 200.0, "leads": 0, "click": 0, "impression": 100}]
    anomalies = detect_anomalies(rows)
    assert any(item["metric"] == "leads" for item in anomalies)


def test_healthy_rows_have_no_anomalies():
    rows = [
        {
            "plan_name": "正常计划",
            "cost": 600,
            "leads": 10,
            "click": 1200,
            "impression": 60000,
            "conversion": 60,
            "revenue": 1500,
        }
    ]
    assert detect_anomalies(rows) == []


def test_empty_rows_return_empty():
    assert detect_anomalies([]) == []


def test_user_threshold_overrides_yaml():
    rows = [
        {"plan_name": "抖音-01", "cost": 1500, "leads": 10, "click": 1000, "impression": 50000}
    ]
    # 默认阈值 120：cpl=150 判异常
    assert any(item["metric"] == "cpl" for item in detect_anomalies(rows))
    # 用户指定 200：150 不满足，不告警
    assert detect_anomalies(rows, thresholds={"cpl": {"op": "gt", "value": 200}}) == []
    # 用户指定 100：150 满足，仍告警
    assert any(
        item["metric"] == "cpl"
        for item in detect_anomalies(rows, thresholds={"cpl": {"op": "gt", "value": 100}})
    )
