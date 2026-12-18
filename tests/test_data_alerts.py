from datetime import date

from app.core import data_alerts


def test_collect_issues_flags_freshness_empty_and_row_change(monkeypatch):
    monkeypatch.setattr(data_alerts, "get_settings", lambda: type("S", (), {"data_max_lag_days": 2})())
    today = date(2026, 12, 17)
    status = {
        "sources": [
            {"name": "广告投放明细", "table": "ad_stat", "latest": date(2026, 12, 10), "rows": 500},
            {"name": "空表", "table": "imp_empty", "latest": None, "rows": 0},
            {"name": "抖音", "table": "imp_douyin", "latest": date(2026, 12, 16), "rows": 60},
            {"name": "附件表", "table": "imp_att_abc", "latest": None, "rows": 0},
        ]
    }
    issues = data_alerts.collect_issues(
        today,
        status=status,
        previous_counts={"imp_douyin": 200},
    )
    codes = {(item["code"], item["table"]) for item in issues}
    assert ("freshness", "ad_stat") in codes
    assert ("empty_table", "imp_empty") in codes
    assert ("row_count_change", "imp_douyin") in codes
    assert ("empty_table", "imp_att_abc") not in codes


def test_run_check_dedupes_notifications_and_persists_state(monkeypatch, tmp_path):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(data_alerts, "_STATE_FILE", state_file)
    today = date(2026, 12, 17)
    status = {
        "sources": [
            {"name": "广告投放明细", "table": "ad_stat", "latest": date(2026, 12, 16), "rows": 120},
            {"name": "空表", "table": "imp_empty", "latest": None, "rows": 0},
        ]
    }
    monkeypatch.setattr(data_alerts.data_status, "build", lambda today=None: status)
    monkeypatch.setattr(data_alerts, "_admin_owners", lambda: ["admin-1"])
    sent = []
    monkeypatch.setattr(
        "app.core.notices.add_notice",
        lambda owner, kind, title, detail, **kw: sent.append((owner, kind, title)) or {"id": "n"},
    )

    first = data_alerts.run_check(today, force=True)
    assert first["notified"] == 1
    assert sent and sent[0][0] == "admin-1" and sent[0][1] == "anomaly"

    # 同日再次强制检查：同一问题不重复发通知
    second = data_alerts.run_check(today, force=True)
    assert second["notified"] == 0
    assert len(sent) == 1

    # 非强制时直接跳过当日已检查
    third = data_alerts.run_check(today, force=False)
    assert third.get("skipped") is True
    assert state_file.exists()
