"""导入预览与确认映射测试：多 Sheet、表头行识别、合计行跳过、列映射覆盖。"""

from __future__ import annotations

import io

import pandas as pd
import pytest

from app.core import data_import as di


def _xlsx_bytes() -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        daily = pd.DataFrame(
            [
                ["2026年12月巨量投放报表", None, None, None, None],
                [None, None, None, None, None],
                ["日期", "计划", "消耗（元）", "线索数", "点击量"],
                ["2026-12-01", "计划A", 100.5, 5, 200],
                ["2026-12-02", "计划A", 120.0, 6, 240],
                ["合计", None, 220.5, 11, 440],
            ]
        )
        daily.to_excel(writer, sheet_name="每日数据", index=False, header=False)
        summary = pd.DataFrame({"计划": ["计划A"], "花费": [220.5]})
        summary.to_excel(writer, sheet_name="汇总", index=False)
    return buffer.getvalue()


def test_preview_detects_sheet_header_and_total_rows():
    preview = di.preview_import_file("巨量12月报表.xlsx", _xlsx_bytes())
    assert preview["kind"] == "excel"
    assert [item["name"] for item in preview["sheets"]] == ["每日数据", "汇总"]
    assert preview["sheet"] == "每日数据"
    assert preview["header_row"] == 2
    assert preview["columns"] == ["日期", "计划", "消耗（元）", "线索数", "点击量"]
    mapping = {item["original"]: item["name"] for item in preview["mapping"]}
    assert mapping["日期"] == "stat_date"
    assert mapping["消耗（元）"] == "cost"
    assert mapping["线索数"] == "leads"
    assert preview["row_count"] == 3
    assert preview["total_rows"] == 1
    assert preview["data_rows"] == 2
    assert preview["date_column"] == "stat_date"
    assert len(preview["sample_rows"]) == 3
    assert preview["sample_rows"][0][0] == "2026-12-01"
    # 原始前 12 行供前端展示表头行候选
    assert preview["raw_rows"][0][0] == "2026年12月巨量投放报表"


def test_preview_switches_sheet_and_rejects_missing_sheet():
    preview = di.preview_import_file("report.xlsx", _xlsx_bytes(), sheet_name="汇总")
    assert preview["sheet"] == "汇总"
    assert preview["header_row"] == 0
    assert preview["columns"] == ["计划", "花费"]
    mapping = {item["original"]: item["name"] for item in preview["mapping"]}
    assert mapping["花费"] == "cost"
    with pytest.raises(di.DataImportError, match="不存在"):
        di.preview_import_file("report.xlsx", _xlsx_bytes(), sheet_name="没有这张表")


def test_preview_csv_header_row_and_total_detection():
    csv = (
        "报表说明,,,\n"
        "日期,计划,消耗,线索\n"
        "2026-12-01,计划A,100,5\n"
        "2026-12-02,计划A,120,6\n"
        "合计,,220,11\n"
    )
    content = csv.encode("utf-8")
    preview = di.preview_import_file("data.csv", content)
    assert preview["kind"] == "csv"
    assert preview["header_row"] == 1
    assert preview["columns"] == ["日期", "计划", "消耗", "线索"]
    assert preview["total_rows"] == 1
    assert preview["data_rows"] == 2
    frame = di._read_dataframe("data.csv", content, header_row=1)
    assert list(frame.columns) == ["日期", "计划", "消耗", "线索"]
    kept, removed = di._drop_total_rows(frame)
    assert removed == 1
    assert len(kept) == 2


def test_apply_column_overrides_validates_and_dedupes():
    columns = di.map_columns(["日期", "消耗"])
    result = di._apply_column_overrides(columns, {"消耗": "spend"})
    assert ("消耗", "spend", "custom") in result
    assert result[0] == ("日期", "stat_date", "dict")
    with pytest.raises(di.DataImportError, match="不合法"):
        di._apply_column_overrides(columns, {"消耗": "花费 金额"})
    with pytest.raises(di.DataImportError, match="重复"):
        di._apply_column_overrides(columns, {"消耗": "stat_date"})


class _FakeResult:
    def __init__(self, value=None):
        self._value = value

    def scalar(self):
        return self._value


class _FakeConn:
    def __init__(self, statements):
        self.statements = statements

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        return _FakeResult()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeEngine:
    def __init__(self):
        self.statements = []

    def begin(self):
        return _FakeConn(self.statements)

    def connect(self):
        return _FakeConn(self.statements)


def test_import_table_with_sheet_header_and_column_map(monkeypatch):
    engine = _FakeEngine()
    monkeypatch.setattr(di, "_table_exists", lambda conn, name: False)
    monkeypatch.setattr(di, "_ensure_registry", lambda _engine=None: None)
    monkeypatch.setattr(di.sql_guard, "reset_allowed_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_schema_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_date_cache", lambda: None)
    monkeypatch.setattr(di.db, "get_rw_engine", lambda: engine)
    monkeypatch.setattr(di.db, "get_read_engine", lambda: engine)

    record = di.import_table(
        "巨量12月报表.xlsx",
        _xlsx_bytes(),
        sheet_name="每日数据",
        header_row=2,
        column_map={"消耗（元）": "spend", "点击量": "clicks"},
        skip_total_rows=True,
        engine=engine,
    )
    names = [item["name"] for item in record["columns"]]
    assert "spend" in names and "clicks" in names and "stat_date" in names
    # 合计行被跳过，只剩两条明细
    assert record["row_count"] == 2
    insert_batches = [
        params
        for sql, params in engine.statements
        if "INSERT INTO `imp_" in sql and params
    ]
    rows = [row for batch in insert_batches for row in (batch if isinstance(batch, list) else [batch])]
    assert any(row.get("spend") == 100.5 for row in rows)
