"""素材生命周期测试：四阶段判定 / 总览排序 / 换新提醒去重 / 替换登记与回访。

创意数据按「7 个投放日 + 起量期 vs 近 3 天」构造：
- 201 投放不足 7 天 → 新品期；
- 202 衰减 1.4% → 稳定期；
- 203 衰减 16.8% → 衰退期；
- 204 近期 ROI 1.1 跌破盈亏线 1.2（起量期 1.67 达标）→ 待换新。
"""

from datetime import date, timedelta

import pytest

from app.core import material_lifecycle

ANCHOR = date(2026, 12, 14)


def _daily(creative_id: int, revenues: list[float]) -> list[dict]:
    """连续投放日：cost 100/天，revenue 按 revenues，末位对齐 ANCHOR。"""
    rows = []
    start = ANCHOR - timedelta(days=len(revenues) - 1)
    for index, revenue in enumerate(revenues):
        rows.append(
            {
                "creative_id": creative_id,
                "stat_date": (start + timedelta(days=index)).isoformat(),
                "cost": 100.0,
                "leads": 8,
                "revenue": revenue,
                "click": 300,
                "impression": 10000,
            }
        )
    return rows


DAILY_ROWS = (
    # 投放 3 天 → 新品
    _daily(201, [220.0, 215.0, 210.0])
    # 衰减 ~1.4% → 稳定
    + _daily(202, [210.0, 210.0, 210.0, 210.0, 205.0, 205.0, 205.0])
    # 衰减 ~16.8%，近期 ROI 1.55 未跌破盈亏线 → 衰退
    + _daily(203, [210.0, 210.0, 210.0, 210.0, 155.0, 155.0, 155.0])
    # 近期 ROI 1.10 跌破盈亏线（起量期 1.67）→ 待换新
    + _daily(204, [210.0, 210.0, 210.0, 210.0, 110.0, 110.0, 110.0])
)

CREATIVE_META = [
    {"creative_id": cid, "title": f"创意-{cid}", "plan_id": 10}
    for cid in (201, 202, 203, 204)
]


@pytest.fixture()
def fake_db(monkeypatch):
    def fake_execute_select(sql, max_rows=None):
        text = sql.lower()
        if "group by creative_id, stat_date" in text:
            return ["creative_id"], [dict(row) for row in DAILY_ROWS]
        if "max(stat_date)" in text:
            return ["anchor"], [{"anchor": ANCHOR.isoformat()}]
        if "min(stat_date)" in text:
            first_days = {}
            for row in DAILY_ROWS:
                cid = int(row["creative_id"])
                if cid not in first_days or row["stat_date"] < first_days[cid]:
                    first_days[cid] = row["stat_date"]
            return ["creative_id"], [
                {"creative_id": cid, "first_day": day} for cid, day in first_days.items()
            ]
        if "from ad_creative" in text:
            return ["creative_id"], [dict(row) for row in CREATIVE_META]
        return [], []

    monkeypatch.setattr(material_lifecycle.db, "execute_select", fake_execute_select)


@pytest.fixture()
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(material_lifecycle, "STATE_FILE", tmp_path / "lifecycle_state.json")
    return material_lifecycle.STATE_FILE


@pytest.fixture()
def notice_recorder(monkeypatch):
    import app.core.metric_alerts as metric_alerts
    import app.core.notices as notices

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(metric_alerts, "_admin_owners", lambda: ["u1"])
    monkeypatch.setattr(notices, "add_notice", lambda owner, kind, title, detail: sent.append((title, detail)))
    return sent


def test_creative_stages_four_stages(fake_db):
    stages = material_lifecycle.creative_stages(days=7)
    assert stages[201]["stage"] == "new"
    assert stages[202]["stage"] == "stable"
    assert stages[203]["stage"] == "declining"
    assert stages[204]["stage"] == "exhausted"
    # 衰退创意的衰减率与近期消耗要给到（供预算建议交叉降档消费）
    assert 0.15 <= stages[203]["roi_decay"] < 0.35
    assert stages[203]["recent_cost"] == 300.0


def test_lifecycle_overview_orders_and_material_link(fake_db, monkeypatch):
    import app.core.material_performance as material_performance

    monkeypatch.setattr(
        material_performance,
        "_linked_materials",
        lambda: {203: {"id": "mat-203", "name": "衰退素材.mp4", "score": 82}},
    )
    result = material_lifecycle.lifecycle_overview(days=7)
    assert result["summary"] == {"new": 1, "stable": 1, "declining": 1, "exhausted": 1}
    # 待换新优先于衰退；素材关联信息随行
    stages = [item["stage"] for item in result["items"]]
    assert stages == ["exhausted", "declining", "stable", "new"]
    declining = next(item for item in result["items"] if item["creative_id"] == 203)
    assert declining["material_id"] == "mat-203"
    assert declining["linked"] is True
    assert declining["creative_title"] == "创意-203"
    need = result["need_refresh"]
    assert [item["creative_id"] for item in need] == [204, 203]


def test_lifecycle_overview_empty_db(monkeypatch):
    monkeypatch.setattr(
        material_lifecycle.db,
        "execute_select",
        lambda sql, max_rows=None: ([], []),
    )
    result = material_lifecycle.lifecycle_overview(days=7)
    assert result["items"] == []
    assert result["summary"] == {"new": 0, "stable": 0, "declining": 0, "exhausted": 0}


def test_refresh_brief_mentions_hook_and_structure():
    brief = material_lifecycle.refresh_brief(
        {"creative_title": "老素材", "launch": {"roi": 2.0}, "roi_decay": 0.3}
    )
    assert "老素材" in brief
    assert "2" in brief and "30%" in brief
    assert "钩子" in brief and "行动引导" in brief


def test_check_declining_dedupe_and_notice(fake_db, isolated_state, notice_recorder):
    first = material_lifecycle.check_declining(notify=True, force=True)
    assert first["skipped"] is False
    assert first["new_count"] == 2  # 204 待换新 + 203 衰退
    assert len(notice_recorder) == 2
    titles = [title for title, _detail in notice_recorder]
    assert any("待换新" in t for t in titles)
    assert any("衰退" in t for t in titles)

    # 同日再跑（force=False）：去重跳过，不再重复通知
    second = material_lifecycle.check_declining(notify=True, force=False)
    assert second["skipped"] is True
    assert second["notified"] == 0
    assert len(notice_recorder) == 2


def test_record_replacement_validations(fake_db, isolated_state):
    with pytest.raises(ValueError, match="不能相同"):
        material_lifecycle.record_replacement(203, 203)
    with pytest.raises(ValueError, match="不在投放创意"):
        material_lifecycle.record_replacement(203, 99999)

    result = material_lifecycle.record_replacement(203, 204)
    assert result["ok"] is True
    state = material_lifecycle._load_state()
    assert state["replacements"]["203"]["new_creative_id"] == 204

    # 同一素材被新创意替换别的旧创意时，旧映射清理
    material_lifecycle.record_replacement(202, 204)
    state = material_lifecycle._load_state()
    assert "203" not in state["replacements"]
    assert state["replacements"]["202"]["new_creative_id"] == 204


def _revisit_rows():
    """替换回访数据：新创意 305 CTR 显著跑赢旧创意 301（各 7 个投放日）。"""
    rows = []
    start = ANCHOR - timedelta(days=6)
    for index in range(7):
        stat_date = (start + timedelta(days=index)).isoformat()
        # 新创意：CTR 3%（click 300 / impression 10000）
        rows.append(
            {
                "creative_id": 305,
                "stat_date": stat_date,
                "cost": 100.0,
                "leads": 10,
                "revenue": 260.0,
                "click": 300,
                "impression": 10000,
            }
        )
        # 旧创意：CTR 1%（click 100 / impression 10000）
        rows.append(
            {
                "creative_id": 301,
                "stat_date": stat_date,
                "cost": 100.0,
                "leads": 4,
                "revenue": 180.0,
                "click": 100,
                "impression": 10000,
            }
        )
    return rows


def test_check_replacements_reports_once(fake_db, isolated_state, notice_recorder, monkeypatch):
    revisit_rows = _revisit_rows()

    def fake_execute_select(sql, max_rows=None):
        text = sql.lower()
        if "group by creative_id, stat_date" in text:
            return ["creative_id"], [dict(row) for row in revisit_rows]
        if "max(stat_date)" in text:
            return ["anchor"], [{"anchor": ANCHOR.isoformat()}]
        if "min(stat_date)" in text:
            return ["creative_id"], [
                {"creative_id": 301, "first_day": (ANCHOR - timedelta(days=6)).isoformat()},
                {"creative_id": 305, "first_day": (ANCHOR - timedelta(days=6)).isoformat()},
            ]
        if "from ad_creative" in text:
            meta = [
                {"creative_id": 301, "title": "衰退素材", "plan_id": 10},
                {"creative_id": 305, "title": "换新素材", "plan_id": 10},
            ]
            return ["creative_id"], meta
        if "creative_id = 301" in text or "creative_id = 305" in text:
            cid = 301 if "creative_id = 301" in text else 305
            window = [row for row in revisit_rows if row["creative_id"] == cid]
            cost = sum(row["cost"] for row in window)
            return ["cost"], [
                {
                    "cost": cost,
                    "impression": sum(row["impression"] for row in window),
                    "click": sum(row["click"] for row in window),
                    "conversion": sum(row["leads"] for row in window),
                    "leads": sum(row["leads"] for row in window),
                    "revenue": sum(row["revenue"] for row in window),
                }
            ]
        return [], []

    monkeypatch.setattr(material_lifecycle.db, "execute_select", fake_execute_select)

    # 新创意还没投放数据 → 登记替换后每天轮询，等满 7 个投放日才回访
    state = {
        "replacements": {
            "301": {"new_creative_id": 305, "since": "2026-12-10", "reported": False}
        }
    }
    material_lifecycle._save_state(state)
    result = material_lifecycle.check_replacements(notify=True)
    assert result["reported"] == 1
    assert len(notice_recorder) == 1
    title, detail = notice_recorder[0]
    assert "换新" in title
    assert "换新素材" in detail and "衰退素材" in detail

    # 已回访的替换不再重复通知
    again = material_lifecycle.check_replacements(notify=True)
    assert again["reported"] == 0
    assert len(notice_recorder) == 1


def test_check_declining_daily_wraps_both(fake_db, isolated_state, notice_recorder):
    result = material_lifecycle.check_declining_daily()
    assert result["ok"] is True
    assert result["declining"]["ok"] is True
    assert "revisit" in result
