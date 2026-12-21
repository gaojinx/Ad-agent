import io
import json

from docx import Document
from openpyxl import load_workbook

from app.core import exporter

COLUMNS = [
    {"key": "plan_name", "label": "计划名称", "type": "string"},
    {"key": "cost", "label": "消耗", "type": "currency"},
    {"key": "cpl", "label": "线索成本", "type": "currency"},
    {"key": "ctr", "label": "点击率", "type": "percent"},
]
ROWS = [
    {"plan_name": "抖音-品牌A", "cost": 12345.67, "cpl": 102.88, "ctr": 0.0321},
    {"plan_name": "=HYPERLINK(\"http://evil\")", "cost": 100, "cpl": None, "ctr": 0.01},
]


def _build(fmt: str):
    return exporter.build_export(
        fmt,
        title="渠道消耗与线索成本",
        question="上周各渠道消耗和线索成本",
        report="# 结论\n- 抖音消耗最高",
        date_start="2026-12-01",
        date_end="2026-12-07",
        columns=COLUMNS,
        rows=ROWS,
    )


def _build_report_only(fmt: str):
    return exporter.build_export(
        fmt,
        title="最近30天ROI低于1的计划",
        question="最近30天ROI低于1的计划",
        report="**回答**\n当前窗口没有符合条件的计划。",
        date_start="2026-11-10",
        date_end="2026-12-09",
        columns=[],
        rows=[],
    )


def test_report_only_exports_are_supported():
    csv_content, _media, _ext = _build_report_only("csv")
    assert "当前窗口没有符合条件的计划" in csv_content.decode("utf-8-sig")

    xlsx_content, _media, _ext = _build_report_only("xlsx")
    workbook = load_workbook(io.BytesIO(xlsx_content))
    assert "报告摘要" in workbook.sheetnames

    docx_content, _media, _ext = _build_report_only("docx")
    document = Document(io.BytesIO(docx_content))
    assert not document.tables
    assert any("当前窗口没有符合条件的计划" in p.text for p in document.paragraphs)

    pdf_content, _media, _ext = _build_report_only("pdf")
    assert pdf_content.startswith(b"%PDF")


def test_csv_has_bom_header_and_escapes_formulas():
    content, media, ext = _build("csv")
    text = content.decode("utf-8-sig")
    assert text.startswith("计划名称,消耗,线索成本,点击率")
    assert "'=HYPERLINK" in text
    assert ext == "csv" and media.startswith("text/csv")


def test_export_includes_source_note():
    content, _media, _ext = exporter.build_export(
        "csv",
        title="渠道消耗与线索成本",
        question="上周各渠道消耗和线索成本",
        report="抖音消耗最高",
        date_start="2026-12-01",
        date_end="2026-12-07",
        columns=COLUMNS,
        rows=ROWS,
        source_note="数据截至 2026-12-16；数据来源 投放主表 ad_stat",
    )
    text = content.decode("utf-8-sig")
    assert "数据说明：数据截至 2026-12-16；数据来源 投放主表 ad_stat" in text

    report_csv, _media, _ext = exporter.build_export(
        "csv",
        title="报告",
        question="q",
        report="结论",
        date_start="",
        date_end="",
        columns=[],
        rows=[],
        source_note="数据截至 2026-12-16",
    )
    assert "数据说明：数据截至 2026-12-16" in report_csv.decode("utf-8-sig")


def test_xlsx_has_data_and_report_sheets():
    content, _media, ext = _build("xlsx")
    assert content[:2] == b"PK"
    workbook = load_workbook(io.BytesIO(content))
    assert workbook.sheetnames == ["投放数据", "分析结论"]
    sheet = workbook["投放数据"]
    values = [row for row in sheet.iter_rows(min_row=6, max_row=8, values_only=True)]
    assert values[0] == ("计划名称", "消耗", "线索成本", "点击率")
    assert values[1][0] == "抖音-品牌A"
    assert sheet["B7"].number_format == "#,##0.00"
    assert sheet["D7"].number_format == "0.00%"


def test_json_has_meta_report_and_rows():
    content, media, ext = _build("json")
    assert ext == "json" and media.startswith("application/json")
    payload = json.loads(content.decode("utf-8"))
    assert payload["title"] == "渠道消耗与线索成本"
    assert payload["question"] == "上周各渠道消耗和线索成本"
    assert payload["date_start"] == "2026-12-01"
    assert payload["date_end"] == "2026-12-07"
    assert payload["report"] == "结论\n· 抖音消耗最高"
    assert payload["columns"] == ["计划名称", "消耗", "线索成本", "点击率"]
    assert payload["rows"][0] == {
        "计划名称": "抖音-品牌A",
        "消耗": 12345.67,
        "线索成本": 102.88,
        "点击率": 0.0321,
    }
    assert payload["rows"][1]["消耗"] == 100
    assert payload["rows"][1]["线索成本"] is None


def test_docx_has_table_and_report():
    content, _media, ext = _build("docx")
    assert content[:2] == b"PK"
    document = Document(io.BytesIO(content))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert "分析结论" in texts
    assert len(document.tables) == 1
    assert document.tables[0].rows[0].cells[0].text == "计划名称"
    assert document.tables[0].rows[1].cells[1].text == "12,345.67"


def test_pdf_is_valid_document():
    content, media, ext = _build("pdf")
    assert content.startswith(b"%PDF")
    assert media == "application/pdf"
    assert len(content) > 1000


def test_unknown_format_rejected():
    try:
        _build("html")
    except ValueError as exc:
        assert "不支持" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("should reject unknown format")


def test_derive_filename_uses_question_and_range():
    name = exporter.derive_filename(
        "上周各计划的消耗和线索成本是多少？", "2026-11-30", "2026-12-06"
    )
    # 口语后缀与标点去掉，拼上统计区间
    assert name == "上周各计划的消耗和线索成本_20261130-20261206"


def test_derive_filename_single_day_and_no_range():
    assert exporter.derive_filename("昨天消耗", "2026-12-08", "2026-12-08") == "昨天消耗_20261208"
    assert exporter.derive_filename("昨天消耗") == "昨天消耗"


def test_derive_filename_falls_back_to_columns():
    name = exporter.derive_filename("", "", "", COLUMNS)
    assert name == "计划名称_消耗_线索成本"
    assert exporter.derive_filename("", "", "", []) == "投放数据"


def test_derive_filename_caps_length():
    long_question = "这是一个" + "特别" * 20 + "长的问题句子"
    assert len(long_question) > 30
    name = exporter.derive_filename(long_question, "2026-12-01", "2026-12-07")
    base = name.split("_")[0]
    assert len(base) == 30
    assert base.startswith("这是一个特别")
