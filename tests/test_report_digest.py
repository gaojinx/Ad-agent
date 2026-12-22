"""定时投放简报（日报 / 周报）：生成内容、订阅校验、调度触发与去重。"""

from datetime import date, datetime

import pytest

from app.core import notices
from app.core import report_digest as rd
from app.core.report_digest import DigestError


def _fake_summary(**_kwargs):
    return {
        "kpis": [
            {"key": "cost", "label": "消耗", "display": "1.2 万元", "delta": 5.2},
            {"key": "leads", "label": "线索数", "display": "120", "delta": 3.4},
            {"key": "cpl", "label": "线索成本", "display": "100.00", "delta": -1.7},
            {"key": "roi", "label": "投产比", "display": "1.85", "delta": None},
        ],
        "channels": [
            {"channel": "douyin", "label": "抖音", "leads": 90, "cpl": 88.9},
            {"channel": "xiaohongshu", "label": "小红书", "leads": 30, "cpl": 110.5},
        ],
        "targets": [
            {"name": "12月线索成本目标", "status": "behind", "pct": 82.3, "gap_text": "超出目标 12.00 元"},
            {"name": "ROI 目标", "status": "achieved", "pct": 120.0, "gap_text": "已达标"},
        ],
        "anomalies": [{"object": "计划A", "metric": "cpl", "metric_label": "线索成本", "value": 150, "unit": "元"}],
    }


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "_SUBSCRIPTION_FILE", tmp_path / "sub.json")
    monkeypatch.setattr(rd, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(rd, "_owners", lambda: ["admin_1"])
    monkeypatch.setattr(rd, "_latest_data_date", lambda: date(2026, 12, 17))
    monkeypatch.setattr(rd.dashboard, "build_summary", _fake_summary)
    # 行动建议两节（预算/素材健康）默认给空结果：单测只关心简报骨架，
    # 具体内容在 test_build_digest_includes_action_sections 单独覆盖
    from app.core import budget_advice, material_lifecycle

    monkeypatch.setattr(
        budget_advice, "build_suggestions", lambda **_kw: {"ok": True, "items": [], "summary": {}}
    )
    monkeypatch.setattr(
        material_lifecycle,
        "lifecycle_overview",
        lambda **_kw: {"ok": True, "items": [], "summary": {}, "need_refresh": []},
    )
    captured: list[tuple] = []
    monkeypatch.setattr(
        notices,
        "add_notice",
        lambda owner, kind, title, detail: captured.append((owner, kind, title, detail)) or {"id": "n1"},
    )
    return captured


def test_build_digest_daily(isolated, monkeypatch):
    calls: list[dict] = []

    def spy(**kwargs):
        calls.append(kwargs)
        return _fake_summary()

    monkeypatch.setattr(rd.dashboard, "build_summary", spy)
    digest = rd.build_digest("daily")
    assert digest["ok"] is True
    assert digest["title"] == "投放日报 · 2026-12-17"
    assert digest["start_date"] == "2026-12-17" and digest["end_date"] == "2026-12-17"
    assert calls == [{"start_date": "2026-12-17", "end_date": "2026-12-17"}]
    detail = digest["detail"]
    assert "消耗 1.2 万元（日环比 +5.2%）" in detail
    assert "线索成本 100.00（日环比 -1.7%）" in detail
    assert "投产比 1.85（日环比 —）" in detail
    assert "渠道：抖音 线索 90 / 成本 88.90；小红书 线索 30 / 成本 110.50" in detail
    assert "目标达成：12月线索成本目标 达成 82.3%（超出目标 12.00 元）；ROI 目标 已达标" in detail
    assert "指标异常 1 条：计划A 线索成本 150元" in detail


def test_build_digest_weekly_window_and_delta(isolated, monkeypatch):
    calls: list[dict] = []

    def spy(**kwargs):
        calls.append(kwargs)
        return _fake_summary()

    monkeypatch.setattr(rd.dashboard, "build_summary", spy)
    digest = rd.build_digest("weekly")
    assert digest["title"] == "投放周报 · 2026-12-11 ~ 2026-12-17"
    assert calls == [{"start_date": "2026-12-11", "end_date": "2026-12-17"}]
    assert "周环比 +5.2%" in digest["detail"]


def test_build_digest_no_data(isolated, monkeypatch):
    monkeypatch.setattr(rd, "_latest_data_date", lambda: None)
    digest = rd.build_digest("daily")
    assert digest["ok"] is False
    assert digest["title"] == "暂无投放数据"


def test_build_digest_includes_target_forecast(isolated, monkeypatch):
    summary = _fake_summary()
    summary["targets"][0]["projection"] = {
        "finished": False,
        "value_text": "92.50元",
        "will_achieve": False,
        "text": "按当前节奏预计到 2026-12-31 线索成本 92.50元，将未达标",
    }
    summary["targets"][1]["projection"] = {
        "finished": True,
        "value_text": "2.10",
        "will_achieve": True,
        "text": "周期已结束：投产比 2.10，已达标",
    }
    monkeypatch.setattr(rd.dashboard, "build_summary", lambda **_k: summary)
    detail = rd.build_digest("daily")["detail"]
    assert "12月线索成本目标 达成 82.3%（超出目标 12.00 元，预计周期末 92.50元 未达标）" in detail
    # 周期已结束的目标不重复追加预测
    assert "ROI 目标 已达标\n" in detail
    assert "2.10" not in detail


def test_build_digest_without_anomalies(isolated, monkeypatch):
    summary = _fake_summary()
    summary["anomalies"] = []
    summary["targets"] = []
    summary["channels"] = []
    monkeypatch.setattr(rd.dashboard, "build_summary", lambda **_k: summary)
    digest = rd.build_digest("daily")
    assert "指标异常：未发现异常" in digest["detail"]
    assert "目标达成" not in digest["detail"]
    assert "渠道：" not in digest["detail"]


def test_subscription_validation(isolated):
    assert rd.get_subscription() == rd.DEFAULT_SUBSCRIPTION
    with pytest.raises(DigestError):
        rd.save_subscription({"frequency": "monthly"})
    with pytest.raises(DigestError):
        rd.save_subscription({"time": "9:00"})
    with pytest.raises(DigestError):
        rd.save_subscription({"time": "25:00"})
    with pytest.raises(DigestError):
        rd.save_subscription({"weekday": 7})
    saved = rd.save_subscription({"enabled": True, "frequency": "weekly", "time": "08:30", "weekday": 4})
    assert saved == {"enabled": True, "frequency": "weekly", "time": "08:30", "weekday": 4}
    assert rd.get_subscription() == saved
    # 局部更新保留其它字段
    updated = rd.save_subscription({"enabled": False})
    assert updated["frequency"] == "weekly" and updated["time"] == "08:30" and updated["enabled"] is False


def test_run_digest_sends_notice_and_records_state(isolated):
    captured = isolated
    result = rd.run_digest("daily", now=datetime(2026, 12, 17, 9, 0, 5))
    assert result["ok"] is True and result["notified_count"] == 1
    assert captured and captured[0][0] == "admin_1" and captured[0][1] == "digest"
    assert captured[0][2] == "投放日报 · 2026-12-17"
    over = rd.overview()
    assert over["last_sent_date"] == "2026-12-17"
    assert over["last_result"]["title"] == "投放日报 · 2026-12-17"
    assert len(over["history"]) == 1
    assert over["frequencies"][0]["value"] == "daily"
    assert over["weekdays"][0] == {"value": 0, "label": "周一"}


def test_run_digest_no_data_marks_sent_without_notice(isolated, monkeypatch):
    captured = isolated
    monkeypatch.setattr(rd, "_latest_data_date", lambda: None)
    result = rd.run_digest("daily", now=datetime(2026, 12, 17, 9, 0, 5))
    assert result["ok"] is False and result["notified_count"] == 0
    assert captured == []


def test_maybe_run_disabled_or_before_time(isolated):
    assert rd.maybe_run(datetime(2026, 12, 17, 9, 0)) is None
    rd.save_subscription({"enabled": True, "frequency": "daily", "time": "09:00"})
    assert rd.maybe_run(datetime(2026, 12, 17, 8, 59)) is None
    assert rd._load_state() == {}


def test_maybe_run_daily_once_per_day(isolated):
    captured = isolated
    rd.save_subscription({"enabled": True, "frequency": "daily", "time": "09:00"})
    first = rd.maybe_run(datetime(2026, 12, 17, 9, 0, 10))
    assert first is not None and first["ok"] is True
    assert len(captured) == 1
    # 同一天稍后再次轮询不重复发送
    assert rd.maybe_run(datetime(2026, 12, 17, 15, 30)) is None
    assert len(captured) == 1
    # 次日到点重新发送
    second = rd.maybe_run(datetime(2026, 12, 18, 9, 0, 15))
    assert second is not None
    assert len(captured) == 2


def test_maybe_run_weekly_weekday_match(isolated):
    captured = isolated
    # 2026-12-17 是周四（weekday=3）
    rd.save_subscription({"enabled": True, "frequency": "weekly", "time": "09:00", "weekday": 4})
    assert rd.maybe_run(datetime(2026, 12, 17, 10, 0)) is None
    rd.save_subscription({"enabled": True, "frequency": "weekly", "time": "09:00", "weekday": 3})
    result = rd.maybe_run(datetime(2026, 12, 17, 10, 0))
    assert result is not None
    assert result["frequency"] == "weekly" and result["frequency_label"] == "周报"
    assert len(captured) == 1


def test_build_digest_includes_action_sections(isolated, monkeypatch):
    """简报的行动建议两节：预算四档 + 素材健康，让日报从「发生了什么」升级为「该做什么」。"""
    from app.core import budget_advice, material_lifecycle

    monkeypatch.setattr(
        budget_advice,
        "build_suggestions",
        lambda **_kw: {
            "ok": True,
            "items": [
                {"action": "reduce", "plan_name": "计划A", "plan_id": 1},
                {"action": "scale", "plan_name": "计划B", "plan_id": 2},
                {"action": "watch", "plan_name": "x", "plan_id": 3},
                {"action": "hold", "plan_name": "y", "plan_id": 4},
            ],
            "summary": {"reduce": 1, "scale": 1, "watch": 1, "hold": 1},
        },
    )
    monkeypatch.setattr(
        material_lifecycle,
        "lifecycle_overview",
        lambda **_kw: {
            "ok": True,
            "summary": {"exhausted": 2, "declining": 1, "stable": 3, "new": 0},
            "need_refresh": [
                {"creative_title": "衰退素材A", "stage": "exhausted"},
                {"creative_title": "衰退素材B", "stage": "exhausted"},
                {"creative_title": "衰退素材C", "stage": "declining"},
            ],
        },
    )
    digest = rd.build_digest("daily")
    detail = digest["detail"]
    assert "预算建议：降计划A、加计划B，观察 1 条、保持 1 条" in detail
    assert "素材健康：待换新 2 条、衰退 1 条（衰退素材A、衰退素材B 等）" in detail


def test_build_digest_action_sections_degrade_silently(isolated, monkeypatch):
    """预算/素材模块异常时只丢该节，简报主体照常生成。"""
    from app.core import budget_advice, material_lifecycle

    def boom(**_kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(budget_advice, "build_suggestions", boom)
    monkeypatch.setattr(material_lifecycle, "lifecycle_overview", boom)
    digest = rd.build_digest("daily")
    assert digest["ok"] is True
    assert "预算建议" not in digest["detail"]
    assert "素材健康" not in digest["detail"]
    assert "核心指标" in digest["detail"]  # 主体内容不受影响
