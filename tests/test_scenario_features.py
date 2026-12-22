"""场景功能测试：素材生命周期 / 预算建议 / A/B 显著性 / 导入平台识别。"""


from app.core import ab_stats, budget_advice, data_import, material_lifecycle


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


# ---------------------------------------------------------------- 素材生命周期
def _lifecycle_fake_db(monkeypatch):
    """三条创意：新品（3 天）/ 稳定（ROI 未衰减）/ 衰退（起量 2.0 → 近期 1.2）。"""
    rows = []
    # 101：投放 14 天，起量期 ROI 2.0，近期 3 天 ROI 1.2（衰减 40% → 待换新）
    for day in range(14):
        stat_date = f"2026-11-{25 + day:02d}" if day < 5 else f"2026-12-{day - 5 + 1:02d}"
        roi = 2.0 if day < 7 else 1.2
        rows.append({"creative_id": 101, "stat_date": stat_date, "cost": 100.0,
                     "leads": 4, "revenue": 100.0 * roi, "click": 60, "impression": 2000})
    # 102：投放 14 天，ROI 恒定 2.0 → 稳定
    for day in range(14):
        stat_date = f"2026-11-{25 + day:02d}" if day < 5 else f"2026-12-{day - 5 + 1:02d}"
        rows.append({"creative_id": 102, "stat_date": stat_date, "cost": 100.0,
                     "leads": 4, "revenue": 200.0, "click": 60, "impression": 2000})
    # 103：只投了 3 天 → 新品期
    for day in range(3):
        rows.append({"creative_id": 103, "stat_date": f"2026-12-{day + 6:02d}", "cost": 100.0,
                     "leads": 4, "revenue": 180.0, "click": 60, "impression": 2000})

    def fake_execute_select(sql, max_rows=None):
        text = sql.lower()
        if "group by creative_id, stat_date" in text:
            return [], list(rows)
        if "from ad_creative" in text:
            return [], [
                {"creative_id": 101, "title": "口播-痛点开场"},
                {"creative_id": 102, "title": "剧情-反转"},
                {"creative_id": 103, "title": "图文-新品"},
            ]
        return [], []

    monkeypatch.setattr(material_lifecycle.db, "execute_select", fake_execute_select)
    monkeypatch.setattr(
        "app.core.material_performance._linked_materials", lambda: {}
    )
    return rows


def test_lifecycle_overview_stages(monkeypatch):
    _lifecycle_fake_db(monkeypatch)
    result = material_lifecycle.lifecycle_overview(days=7)
    stages = {item["creative_id"]: item["stage"] for item in result["items"]}
    assert stages[101] == "exhausted"  # 衰减 40% 且近期 ROI 1.2 = 盈亏线
    assert stages[102] == "stable"
    assert stages[103] == "new"
    by_id = {item["creative_id"]: item for item in result["items"]}
    assert by_id[101]["roi_decay"] == 0.4
    assert result["summary"]["exhausted"] == 1
    # 换新队列包含 101 且 brief 可用
    refresh = result["need_refresh"]
    assert any(item["creative_id"] == 101 for item in refresh)
    brief = material_lifecycle.refresh_brief(by_id[101])
    assert "口播-痛点开场" in brief
    assert "钩子" in brief


def test_check_declining_dedupes_same_day(monkeypatch, tmp_path):
    _lifecycle_fake_db(monkeypatch)
    monkeypatch.setattr(material_lifecycle, "STATE_FILE", tmp_path / "lifecycle.json")
    sent: list[tuple] = []
    monkeypatch.setattr(
        "app.core.notices.add_notice",
        lambda owner, kind, title, detail: sent.append((owner, kind, title)),
    )
    monkeypatch.setattr(
        "app.core.metric_alerts._admin_owners", lambda: ["admin-1"]
    )
    first = material_lifecycle.check_declining(notify=True, force=True)
    assert first["new_count"] == 1
    assert len(sent) == 1
    # 同日重复执行：去重，不再发
    second = material_lifecycle.check_declining(notify=True, force=False)
    assert second.get("skipped") is True
    assert len(sent) == 1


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
