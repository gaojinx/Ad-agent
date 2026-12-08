from app.core.anomalies import check_metric_consistency


def test_detects_wrong_cpl_formula():
    rows = [
        {
            "plan_name": "抖音-线索-01",
            "cost": 1000.0,
            "leads": 10,
            "conversion": 100,
            "cpl": 10.0,
        }
    ]
    issues = check_metric_consistency(rows)
    assert len(issues) == 1
    assert issues[0]["metric"] == "cpl"
    assert issues[0]["threshold"] == 100.0
    assert issues[0]["kind"] == "consistency"


def test_small_sample_rounding_not_reported():
    # click=7 / impression=4000 = 0.00175，SQL ROUND(...,4) 后 0.0018 属末位舍入
    rows = [{"plan_name": "抖音-线索-01", "click": 7, "impression": 4000, "ctr": 0.0018}]
    assert check_metric_consistency(rows) == []


def test_wrong_value_with_raw_columns_still_detected():
    rows = [{"plan_name": "抖音-线索-01", "click": 7, "impression": 4000, "ctr": 0.5}]
    issues = check_metric_consistency(rows)
    assert len(issues) == 1
    assert issues[0]["metric"] == "ctr"


def test_accepts_consistent_metrics():
    rows = [
        {
            "plan_name": "抖音-线索-01",
            "cost": 1000.0,
            "impression": 10000,
            "click": 200,
            "leads": 10,
            "conversion": 20,
            "revenue": 2000.0,
            "cpl": 100.0,
            "ctr": 0.02,
            "cvr": 0.1,
            "cpm": 100.0,
            "roi": 2.0,
        }
    ]
    assert check_metric_consistency(rows) == []
