"""A/B 显著性测试：两比例 z 检验 / 最小样本量 / 样本充足度 / verdict 汇总。"""

from app.core import ab_stats


def test_two_proportion_z_significant():
    # CTR 3% vs 2%，10 万曝光：差异极显著，方向 a
    result = ab_stats.two_proportion_z(3000, 100000, 2000, 100000)
    assert result["ok"] is True
    assert result["significant"] is True
    assert result["direction"] == "a"
    assert result["p_value"] < 0.05


def test_two_proportion_z_not_significant():
    # CTR 2.0% vs 2.1%，小样本：p 值应远大于 0.05
    result = ab_stats.two_proportion_z(20, 1000, 21, 1000)
    assert result["ok"] is True
    assert result["significant"] is False


def test_two_proportion_z_zero_sample():
    result = ab_stats.two_proportion_z(10, 0, 5, 0)
    assert result["ok"] is False
    assert result["significant"] is False


def test_two_proportion_z_same_rate():
    result = ab_stats.two_proportion_z(100, 10000, 100, 10000)
    assert result["z"] == 0.0
    assert result["p_value"] == 1.0
    assert result["direction"] == "same"


def test_required_impressions_grows_with_gap():
    tiny = ab_stats.required_impressions(0.02, 0.021)
    big = ab_stats.required_impressions(0.02, 0.04)
    assert tiny is not None and big is not None
    assert big < tiny  # 差距越大需要的样本越少
    # 差距为 0 时无从检出
    assert ab_stats.required_impressions(0.02, 0.02) is None


def test_sample_note_thresholds():
    assert "样本不足" in ab_stats.sample_note(200, 50, 50)  # 消耗 < 300
    assert "样本不足" in ab_stats.sample_note(500, 3, 2)  # 转化/线索偏少
    assert ab_stats.sample_note(500, 30, 20) == ""  # 充足
    assert ab_stats.sample_note(500, 30) == ""  # leads 缺省 0 → 但转化够 → 空


def _item(cost, impression, click, conversion, roi, cpl, title="素材"):
    return {
        "title": title,
        "creative_title": title,
        "cost": cost,
        "impression": impression,
        "click": click,
        "conversion": conversion,
        "roi": roi,
        "cpl": cpl,
    }


def test_verdict_reports_significant_winner():
    # CTR 3% vs 2%、CVR 2% vs 1%：双双显著更优
    a = _item(5000, 500000, 15000, 300, 2.0, 120.0, "新素材")
    b = _item(5000, 500000, 10000, 100, 1.0, 130.0, "旧素材")
    result = ab_stats.verdict(a, b)
    assert result["ok"] is True
    assert result["a"]["title"] == "新素材"
    assert result["b"]["title"] == "旧素材"
    assert result["significant"] is True
    assert result["conclusion"] == "已有统计学显著的差异，可以下结论"
    # CTR/CVR 双双方向 a
    assert all(t.get("direction") == "a" for t in result["tests"] if t.get("testable"))


def test_verdict_small_sample_conclusion():
    a = _item(300, 20000, 400, 8, 1.5, 80.0, "A 素材")
    b = _item(300, 20000, 430, 9, 1.4, 90.0, "B 素材")
    result = ab_stats.verdict(a, b)
    assert result["significant"] is False
    # 小差距未显著时，结论应提示「再跑多少可判定」或继续观察，而不是下结论
    conclusion = result["conclusion"]
    assert "显著" not in conclusion or "未达" in conclusion
    assert isinstance(conclusion, str) and conclusion


def test_verdict_zero_sample_not_testable():
    a = _item(0, 0, 0, 0, None, None, "A")
    b = _item(0, 0, 0, 0, None, None, "B")
    result = ab_stats.verdict(a, b)
    assert result["significant"] is False
    assert all(not t.get("testable") for t in result["tests"])
    assert "无法检验" in result["conclusion"]
