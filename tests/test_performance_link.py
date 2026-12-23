"""工坊投放数据联动测试：成片↔创意绑定、窗口聚合拉取、粘贴报表解析。"""

import pytest

from app.core import data_import, material_performance, video_review


# ---------------------------------------------------------------- 成片 ↔ 创意绑定
def test_performance_link_roundtrip(monkeypatch):
    manifest = {"job_id": "vr_demo", "items": [{"file": "a.mp4", "name": "A", "ok": True}]}
    monkeypatch.setattr(
        video_review.video_render, "get_job", lambda job_id: manifest if job_id == "vr_demo" else None
    )
    bindings: dict = {}

    def fake_set(material_id, creative_id, title=""):
        if creative_id is None:
            bindings.pop(material_id, None)
            return None
        bindings[material_id] = creative_id
        return {"creative_id": creative_id, "title": title}

    def fake_get(material_id):
        if material_id not in bindings:
            return None
        return {"creative_id": bindings[material_id], "title": "口播-痛点"}

    monkeypatch.setattr(video_review.material_analysis, "set_creative_binding", fake_set)
    monkeypatch.setattr(video_review.material_analysis, "get_creative_binding", fake_get)

    # 未绑定
    link = video_review.get_performance_link("vr_demo", "a.mp4")
    assert link["ok"] is True
    assert link["creative_id"] is None
    assert link["material_id"].startswith("r_")

    # 绑定
    result = video_review.set_performance_link("vr_demo", "a.mp4", 101, title="口播-痛点")
    assert result["creative_id"] == 101
    assert video_review.get_performance_link("vr_demo", "a.mp4")["creative_title"] == "口播-痛点"

    # 文件不属于任务
    with pytest.raises(video_review.ReviewError, match="不属于"):
        video_review.get_performance_link("vr_demo", "b.mp4")
    with pytest.raises(video_review.ReviewError, match="渲染任务不存在"):
        video_review.set_performance_link("vr_none", "a.mp4", 1)


# ---------------------------------------------------------------- 窗口聚合拉取
def test_creative_window_metrics(monkeypatch):
    def fake_execute_select(sql, max_rows=None):
        if "sum(" in sql.lower() and "ad_stat" in sql.lower():
            assert "'2026-12-01'" in sql and "'2026-12-07'" in sql
            assert "creative_id = 101" in sql
            return [], [{"cost": 2100.0, "impression": 70000, "click": 2100,
                         "leads": 42, "conversion": 63, "revenue": 6300.0}]
        return [], []

    monkeypatch.setattr(material_performance.db, "execute_select", fake_execute_select)
    result = material_performance.creative_window_metrics(101, "2026-12-01", "2026-12-07")
    assert result["ok"] is True
    metrics = result["metrics"]
    assert metrics["cost"] == 2100.0
    assert metrics["cpl"] == 50.0
    assert metrics["roi"] == 3.0
    assert metrics["ctr"] == 0.03


def test_creative_window_metrics_validations(monkeypatch):
    monkeypatch.setattr(
        material_performance.db,
        "execute_select",
        lambda sql, max_rows=None: ([], [{"cost": 0, "impression": 0, "click": 0,
                                          "leads": 0, "conversion": 0, "revenue": 0}]),
    )
    with pytest.raises(ValueError, match="日期"):
        material_performance.creative_window_metrics(101, "", "2026-12-07")
    with pytest.raises(ValueError, match="不能晚于"):
        material_performance.creative_window_metrics(101, "2026-12-08", "2026-12-01")
    empty = material_performance.creative_window_metrics(101, "2026-12-01", "2026-12-07")
    assert empty["ok"] is False
    assert "没有投放数据" in empty["reason"]


# ---------------------------------------------------------------- 粘贴报表解析
def test_parse_metrics_row_with_header():
    text = "\n".join([
        "投放日期,计划名称,消耗（元）,展示次数,点击量,转化数,成交金额（元）",
        "2026-12-01,计划A,300,10000,300,9,900",
        "2026-12-02,计划A,500,15000,420,12,1500",
    ])
    result = data_import.parse_metrics_row(text)
    assert result["ok"] is True
    assert result["rows"] == 2
    assert result["metrics"]["spend"] == 800.0
    assert result["metrics"]["impressions"] == 25000
    assert result["metrics"]["clicks"] == 720
    assert result["metrics"]["conversions"] == 21
    assert result["metrics"]["revenue"] == 2400.0
    assert result["date_start"] == "2026-12-01"
    assert result["date_end"] == "2026-12-02"


def test_parse_metrics_row_tsv_and_thousands():
    text = "\n".join([
        "统计日期\t花费\t曝光量\t点击量\t表单提交",
        "2026/12/03\t1,200.5\t30,000\t800\t15",
    ])
    result = data_import.parse_metrics_row(text)
    assert result["ok"] is True
    assert result["metrics"]["spend"] == 1200.5
    assert result["metrics"]["impressions"] == 30000
    assert result["metrics"]["revenue"] == 0.0
    assert result["date_start"] == "2026-12-03"


def test_parse_metrics_row_rejects_headerless():
    with pytest.raises(data_import.DataImportError, match="表头"):
        data_import.parse_metrics_row("300,10000,900,40")
    with pytest.raises(data_import.DataImportError, match="没有可解析"):
        data_import.parse_metrics_row("  \n  ")
