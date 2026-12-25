"""场景功能测试：预算建议 / A/B 显著性 / 导入平台识别。"""


from app.core import ab_stats, budget_advice, data_import


# ---------------------------------------------------------------- A/B 显著性
def test_two_proportion_z_significant_and_noise():
    # 明显差异：20% vs 10%，各 5000 次曝光 → z≈5.6，显著
    clear = ab_stats.two_proportion_z(1000, 5000, 500, 5000)
    assert clear["significant"] is True
    assert clear["p_value"] < 0.001
    assert clear["direction"] == "a"
    # 噪音区间：差异极小
    noise = ab_stats.two_proportion_z(1001, 5000, 1000, 5000)
    assert noise["significant"] is False
    # 样本量为 0
    empty = ab_stats.two_proportion_z(0, 0, 1, 10)
    assert empty["ok"] is False


def test_required_impressions_grows_with_smaller_gap():
    big_gap = ab_stats.required_impressions(0.20, 0.10)
    small_gap = ab_stats.required_impressions(0.11, 0.10)
    assert big_gap is not None and small_gap is not None
    assert small_gap > big_gap * 10  # 差距越小所需样本越大（平方级）


def test_sample_note_thresholds():
    assert "消耗" in ab_stats.sample_note(120, 3, 2)
    assert ab_stats.sample_note(800, 30, 20) == ""


def test_verdict_conclusions():
    base_a = {"title": "A", "cost": 5000, "impression": 100000, "click": 3000,
              "conversion": 90, "cpl": 50, "roi": 2.5}
    base_b = {"title": "B", "cost": 5000, "impression": 100000, "click": 2200,
              "conversion": 40, "cpl": 55, "roi": 2.0}
    result = ab_stats.verdict(base_a, base_b)
    assert result["ok"] is True
    tests = {t["key"]: t for t in result["tests"]}
    assert tests["ctr"]["significant"] is True
    assert result["significant"] is True
    assert "下结论" in result["conclusion"]

    # 噪音场景：小差异小样本 → 提示再跑消耗或别下结论
    weak_a = {"title": "A", "cost": 200, "impression": 4000, "click": 120,
              "conversion": 3, "cpl": 66, "roi": 1.8}
    weak_b = {"title": "B", "cost": 180, "impression": 3500, "click": 98,
              "conversion": 2, "cpl": 90, "roi": 1.5}
    weak = ab_stats.verdict(weak_a, weak_b)
    assert weak["significant"] is False
    assert ("再跑" in weak["conclusion"]) or ("噪音" in weak["conclusion"])


# ---------------------------------------------------------------- 预算建议
def _plan_row(plan_id, name, cost, leads, revenue, budget=1000):
    return {"plan_id": plan_id, "plan_name": name, "channel": "douyin",
            "budget": budget, "cost": cost, "leads": leads, "revenue": revenue,
            "impression": 10000, "click": 500}


def test_verdict_branches():
    roi_floor, cpl_threshold = 1.2, 120.0
    # 加预算：ROI 2.0（≥1.8 放量线）且 CPL 健康
    action, _, _ = budget_advice._verdict(
        {"cost": 2000, "roi": 2.0, "cpl": 80.0}, {"cost": 1500, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "scale"
    # 降预算：ROI 0.8 低于盈亏线
    action, reasons, _ = budget_advice._verdict(
        {"cost": 2000, "roi": 0.8, "cpl": 100.0}, {"cost": 1500, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "reduce"
    assert any("盈亏线" in r for r in reasons)
    # 降预算：CPL 超阈值 30%
    action, _, _ = budget_advice._verdict(
        {"cost": 2000, "roi": 1.5, "cpl": 170.0}, {"cost": 1500, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "reduce"
    # 观察：ROI 达标但环比大幅下滑
    action, _, _ = budget_advice._verdict(
        {"cost": 900, "roi": 1.5, "cpl": 90.0}, {"cost": 2000, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "watch"
    # 稳：正常区间
    action, _, _ = budget_advice._verdict(
        {"cost": 1500, "roi": 1.35, "cpl": 100.0}, {"cost": 1500, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "hold"
    # 样本太小 → 观察
    action, _, _ = budget_advice._verdict(
        {"cost": 50, "roi": 3.0, "cpl": 30.0}, {"cost": 0, "roi": None, "cpl": None},
        roi_floor, cpl_threshold,
    )
    assert action == "watch"


def test_build_suggestions_with_fake_db(monkeypatch):
    def fake_execute_select(sql, max_rows=None):
        if "max(stat_date)" in sql.lower():
            return ["anchor"], [{"anchor": "2026-12-08"}]
        if "from ad_plan p left join" in sql.lower():
            # 当前窗口（含 12-02~12-08）与上一窗口靠 SQL 内日期区分
            if "2026-12-01" in sql:  # 上一窗口 11-25 ~ 12-01
                return [], [_plan_row(2, "快手-05", 2000, 10, 1200)]
            return [], [
                _plan_row(1, "抖音-01", 3000, 30, 7000),   # scale
                _plan_row(2, "快手-05", 1500, 8, 900),     # reduce（roi 0.6）
                _plan_row(3, "小红书-02", 800, 6, 900),    # hold
            ]
        return [], []

    monkeypatch.setattr(budget_advice.db, "execute_select", fake_execute_select)
    result = budget_advice.build_suggestions(days=7)
    assert result["ok"] is True
    by_action = {}
    for item in result["items"]:
        by_action.setdefault(item["action"], []).append(item)
    assert by_action["scale"][0]["plan_name"] == "抖音-01"
    assert by_action["reduce"][0]["plan_name"] == "快手-05"
    assert result["summary"]["total"] == 3
    assert "人工执行" in result["note"]


# ---------------------------------------------------------------- 导入平台识别
def test_detect_platform_qianchuan():
    headers = ["投放日期", "计划名称", "消耗（元）", "展示次数", "点击量", "成交金额（元）", "账户名称"]
    result = data_import.detect_platform(headers)
    assert result["template_id"] == "qianchuan"
    assert result["confidence"] >= 0.8
    assert result["alias_hits"] >= 6


def test_detect_platform_unknown_falls_to_generic_hint():
    headers = ["日期", "消耗", "展示", "点击"]
    result = data_import.detect_platform(headers)
    assert result["alias_rate"] > 0.5
    assert result["label"]  # 至少给出可读标签（通用或未识别提示）
