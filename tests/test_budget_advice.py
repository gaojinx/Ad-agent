"""预算建议测试：四档确定性规则 / 生命周期交叉降档 / 输出结构。

阈值取自指标口径配置（metrics.yaml：ROI 盈亏线 1.2、CPL 阈值 120），
放量线 = 1.2 × 1.5 = 1.8。
"""

from datetime import date

import pytest

from app.core import budget_advice

ANCHOR = date(2026, 12, 14)
ROI_FLOOR = 1.2
CPL_THRESHOLD = 120.0
SCALE_LINE = ROI_FLOOR * budget_advice.SCALE_MULTIPLIER


def _metrics(cost: float, leads: float, revenue: float) -> dict:
    return {
        "cost": round(cost, 2),
        "leads": int(leads),
        "roi": round(revenue / cost, 2) if cost else None,
        "cpl": round(cost / leads, 2) if leads else None,
    }


# ---------------------------------------------------------------- _verdict 纯规则
def test_verdict_watch_when_window_cost_tiny():
    action, reasons, _impact = budget_advice._verdict(
        _metrics(80, 2, 100), _metrics(300, 5, 500), ROI_FLOOR, CPL_THRESHOLD
    )
    assert action == "watch"
    assert any("样本太小" in reason for reason in reasons)


def test_verdict_reduce_when_roi_below_floor():
    action, reasons, _impact = budget_advice._verdict(
        _metrics(3000, 10, 900), _metrics(3000, 10, 900), ROI_FLOOR, CPL_THRESHOLD
    )
    assert action == "reduce"
    assert any("盈亏线" in reason for reason in reasons)


def test_verdict_reduce_when_cpl_exceeds_threshold():
    # ROI 达标但 CPL 超阈值 30% 以上：降预算
    action, _reasons, _impact = budget_advice._verdict(
        _metrics(3000, 10, 6000), _metrics(3000, 10, 6000), ROI_FLOOR, CPL_THRESHOLD
    )
    # CPL = 300 > 156 → reduce（ROI 2.0 也救不回来：CPL 超限优先降）
    assert action == "reduce"


def test_verdict_scale_when_healthy():
    action, reasons, _impact = budget_advice._verdict(
        _metrics(3000, 30, 6000), _metrics(3000, 30, 6000), ROI_FLOOR, CPL_THRESHOLD
    )
    # ROI 2.0 ≥ 1.8、CPL 100 未超、环比持平 → 加预算
    assert action == "scale"
    assert any("放量线" in reason for reason in reasons)


def test_verdict_watch_when_cost_falling():
    # ROI 在盈亏线上、未达放量线，但环比消耗大幅下滑 → 观察
    action, _reasons, _impact = budget_advice._verdict(
        _metrics(1000, 10, 1500), _metrics(3000, 30, 4500), ROI_FLOOR, CPL_THRESHOLD
    )
    assert action == "watch"


def test_verdict_hold_when_normal():
    action, reasons, impact = budget_advice._verdict(
        _metrics(2000, 16, 2400), _metrics(2000, 16, 2400), ROI_FLOOR, CPL_THRESHOLD
    )
    # ROI 1.2、CPL 125 略超阈值但未到 30%：不在降档条件里 → hold
    assert action == "hold"
    assert reasons and impact


# ---------------------------------------------------------------- 完整链路 + 交叉降档
PLAN_CURRENT_ROWS = [
    # ROI 2.2 达到放量线、CPL 116.7 健康：本应「加预算」；但计划内有衰退创意 → 交叉降档为「观察」
    {"plan_id": 10, "plan_name": "抖音-大促", "channel": "douyin", "budget": 1000.0,
     "cost": 7000.0, "leads": 60, "revenue": 15400.0, "impression": 70000, "click": 2100},
    # ROI 2.0、CPL 100 健康、无衰退创意 → 真正的「加预算」
    {"plan_id": 11, "plan_name": "快手-品牌", "channel": "kuaishou", "budget": 800.0,
     "cost": 5000.0, "leads": 50, "revenue": 10000.0, "impression": 50000, "click": 1500},
    # CPL 300 超阈值 156 → 降预算
    {"plan_id": 12, "plan_name": "小红书-线索", "channel": "xiaohongshu", "budget": 600.0,
     "cost": 3000.0, "leads": 10, "revenue": 3000.0, "impression": 30000, "click": 600},
    # 窗口消耗 80 < 100 → 观察（样本太小）
    {"plan_id": 13, "plan_name": "抖音-测试", "channel": "douyin", "budget": 200.0,
     "cost": 80.0, "leads": 2, "revenue": 100.0, "impression": 800, "click": 40},
]

CREATIVE_PLAN_ROWS = [
    {"creative_id": 103, "plan_id": 10, "title": "衰退中的口播"},
    {"creative_id": 111, "plan_id": 11, "title": "健康素材"},
]

STAGES = {
    # 计划 10 的 103：衰退期（recent_cost 有量级）
    103: {"stage": "declining", "stage_label": "衰退期", "roi_decay": 0.2,
          "recent_cost": 300.0, "recent": {"roi": 1.4}, "launch": {"roi": 1.75},
          "active_days": 12},
}


@pytest.fixture()
def fake_db(monkeypatch):
    from app.core import material_lifecycle

    def fake_execute_select(sql, max_rows=None):
        text = sql.lower()
        if "max(stat_date)" in text:
            return ["anchor"], [{"anchor": ANCHOR.isoformat()}]
        if "from ad_plan p left join ad_stat s" in text:
            # 当前窗口 vs 上一等长窗口：上期消耗与当前一致（环比持平）
            return ["plan_id"], [dict(row) for row in PLAN_CURRENT_ROWS]
        if "from ad_creative" in text:
            return ["creative_id"], [dict(row) for row in CREATIVE_PLAN_ROWS]
        return [], []

    monkeypatch.setattr(budget_advice.db, "execute_select", fake_execute_select)
    # 生命周期交叉检查：只喂计划 10 的衰退创意（103）
    monkeypatch.setattr(material_lifecycle, "creative_stages", lambda **_kw: dict(STAGES))


def test_build_suggestions_cross_downgrade_on_fatigue(fake_db):
    result = budget_advice.build_suggestions(days=7)
    by_plan = {item["plan_id"]: item for item in result["items"]}

    # 计划 10：指标达标但主力创意衰退 → 降档为「观察」，理由里带出换新建议
    plan10 = by_plan[10]
    assert plan10["action"] == "watch"
    assert any("衰退" in reason for reason in plan10["reasons"])
    assert any("换新" in step for step in plan10["impact"])

    # 计划 11：指标健康且无衰退创意 → 保持「加预算」
    assert by_plan[11]["action"] == "scale"
    assert any("放量线" in reason for reason in by_plan[11]["reasons"])

    # 计划 12：CPL 超阈值 30% → 降预算；计划 13：窗口消耗不足 → 观察
    assert by_plan[12]["action"] == "reduce"
    assert by_plan[13]["action"] == "watch"
    assert any("样本太小" in reason for reason in by_plan[13]["reasons"])

    # 汇总计数与排序：降预算最优先，其余按消耗降序
    assert result["summary"]["reduce"] == 1
    assert result["summary"]["scale"] == 1
    assert result["summary"]["watch"] == 2
    assert [item["plan_id"] for item in result["items"]][0] == 12


def test_build_suggestions_empty_db(monkeypatch):
    monkeypatch.setattr(
        budget_advice.db,
        "execute_select",
        lambda sql, max_rows=None: ([], []),
    )
    result = budget_advice.build_suggestions(days=7)
    assert result["ok"] is True
    assert result["items"] == []
    assert result["note"] == "暂无投放数据"


def test_plan_fatigue_groups_by_plan(fake_db):
    fatigue = budget_advice._plan_fatigue()
    assert set(fatigue.keys()) == {10}
    entry = fatigue[10]["items"][0]
    assert entry["creative_id"] == 103
    assert entry["title"] == "衰退中的口播"
    assert entry["stage"] == "declining"
    assert entry["roi_decay"] == 0.2


# ---------------------------------------------------------------- 平台阈值分治
def test_platform_threshold_override_and_fallback(monkeypatch):
    from app.core import meta_store

    metrics = {
        "roi": {"threshold": 1.2, "platforms": {"douyin": {"threshold": 1.3}}},
        "cpl": {"threshold": 120},
    }
    monkeypatch.setattr(meta_store, "load_metrics_config", lambda: metrics)
    assert meta_store.platform_threshold("roi", "douyin") == 1.3
    # 未覆盖的渠道 / 未配置 platforms 的指标都回退 None（调用方用全局线）
    assert meta_store.platform_threshold("roi", "kuaishou") is None
    assert meta_store.platform_threshold("cpl", "douyin") is None
    assert meta_store.platform_threshold("roi", "") is None


def test_build_suggestions_applies_channel_thresholds(fake_db, monkeypatch):
    from app.core import meta_store

    # 抖音 CPL 线收紧到 80：计划 10（抖音，CPL 116.7、ROI 2.2）会从「观察」变「降预算」
    monkeypatch.setattr(
        meta_store,
        "load_metrics_config",
        lambda: {
            "roi": {"threshold": 1.2},
            "cpl": {"threshold": 120, "platforms": {"douyin": {"threshold": 80}}},
        },
    )
    result = budget_advice.build_suggestions(days=7)
    by_plan = {item["plan_id"]: item for item in result["items"]}
    # 抖音线生效：CPL 116.7 超过 80×1.3=104 → 降预算，理由里写明按抖音线
    assert by_plan[10]["action"] == "reduce"
    assert any("¥80" in reason for reason in by_plan[10]["reasons"])
    # 快手未覆盖 → 全局 120 线，计划 11 依旧加预算（CPL 100 健康）
    assert by_plan[11]["action"] == "scale"
    # 返回结构透出抖音的平台生效线
    assert result["platform_thresholds"]["douyin"] == {
        "label": "抖音",
        "roi_floor": 1.2,
        "cpl_threshold": 80,
    }


def test_build_suggestions_without_platform_override_unchanged(fake_db, monkeypatch):
    """不配 platforms 时与全局线行为一致，platform_thresholds 为空。"""
    from app.core import meta_store

    monkeypatch.setattr(
        meta_store,
        "load_metrics_config",
        lambda: {"roi": {"threshold": 1.2}, "cpl": {"threshold": 120}},
    )
    result = budget_advice.build_suggestions(days=7)
    by_plan = {item["plan_id"]: item for item in result["items"]}
    # 无覆盖：与 test_build_suggestions_cross_downgrade_on_fatigue 相同的判定
    assert by_plan[10]["action"] == "watch"
    assert by_plan[11]["action"] == "scale"
    assert result["platform_thresholds"] == {}
