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
    rows = [{"plan_name": "测试计划", "cost": 800.0, "leads": 0, "click": 80, "impression": 20000}]
    anomalies = detect_anomalies(rows)
    assert any(item["metric"] == "leads" for item in anomalies)


def test_small_sample_is_not_judged():
    """曝光不足 1000 时 CTR 抖动属于噪声，不判异常；线索不足 3 条不判 CPL。"""
    tiny = [{"plan_name": "冷启计划", "cost": 60, "leads": 1, "click": 5, "impression": 300}]
    anomalies = detect_anomalies(tiny)
    assert not any(item["metric"] in {"ctr", "cpl"} for item in anomalies)


def test_anomaly_carries_funnel_stage():
    rows = [{"plan_name": "快手-01", "cost": 100, "leads": 5, "click": 100, "impression": 50000}]
    ctr = next(item for item in detect_anomalies(rows) if item["metric"] == "ctr")
    assert ctr["stage"] == "曝光→点击"


def test_min_sample_can_be_overridden_by_config():
    """metrics.yaml 里把 min_sample 调成 0 后，小样本也会参与判定。"""
    tiny = [{"plan_name": "冷启计划", "cost": 60, "leads": 1, "click": 2, "impression": 300}]
    metrics = {
        "ctr": {
            "display_name": "点击率",
            "threshold": 0.015,
            "threshold_op": "lt",
            "unit": "%",
            "min_sample_field": "impression",
            "min_sample": 0,
        }
    }
    anomalies = detect_anomalies(tiny, metrics)
    assert any(item["metric"] == "ctr" for item in anomalies)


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
