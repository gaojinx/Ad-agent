"""导出文件生成：CSV / Excel / Word / PDF / JSON。

输入是前端已拿到的表格数据，后端只负责排版与编码，不重新查库。
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape

FORMATS = {
    "csv": ("text/csv; charset=utf-8", "csv"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "json": ("application/json; charset=utf-8", "json"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "docx",
    ),
    "pdf": ("application/pdf", "pdf"),
}

_MARKDOWN_PATTERNS = (
    (re.compile(r"^#{1,6}\s*", re.MULTILINE), ""),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"__(.+?)__"), r"\1"),
    (re.compile(r"`{1,3}([^`]*)`{1,3}"), r"\1"),
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
)


def safe_filename(name: str, ext: str) -> str:
    base = re.sub(r'[\\/:*?"<>|\r\n]+', "-", str(name or "")).strip(" .-")
    base = re.sub(r"\.(csv|xlsx|json|docx|pdf)$", "", base, flags=re.IGNORECASE)
    return f"{base or 'ad-agent-export'}.{ext}"


# 问句里常见的口语后缀，进文件名前去掉
_FILENAME_SUFFIXES = ("是多少", "有多少", "怎么样", "什么情况", "呢", "吗", "么")


def derive_filename(
    question: str = "",
    date_start: str = "",
    date_end: str = "",
    columns: list[Any] | None = None,
) -> str:
    """从问句 / 列头 / 时间区间推导贴合表格内容的文件名（不含扩展名）。

    优先用户问句（去掉口语后缀与标点），无问句时用前几个列头，
    再拼上统计区间，例如「上周各计划的消耗和线索成本_20261130-20261206」。
    """
    text = re.sub(r"\s+", " ", str(question or "")).strip()
    text = re.sub(r"[？?。！!，,、；;~～]+$", "", text)
    for suffix in _FILENAME_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix) + 1:
            text = text[: -len(suffix)]
            break
    text = text[:30].strip()
    if not text:
        labels: list[str] = []
        for item in columns or []:
            label = str((item or {}).get("label") or "").strip()
            if label and label not in labels:
                labels.append(label)
        text = "_".join(labels[:3])[:30]
    if not text:
        text = "投放数据"

    start = str(date_start or "")[:10].replace("-", "")
    end = str(date_end or "")[:10].replace("-", "")
    if start and end and start != end:
        return f"{text}_{start}-{end}"
    if start or end:
        return f"{text}_{start or end}"
    return text


def content_disposition(name: str, ext: str) -> str:
    full = safe_filename(name, ext)
    ascii_name = full.encode("ascii", "ignore").decode("ascii").strip(" .-")
    if not ascii_name or ascii_name == ext:
        ascii_name = f"export.{ext}"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(full)}"


def clean_markdown(text: str) -> str:
    """把报告 Markdown 压成适合文档排版的纯文本。"""
    lines: list[str] = []
    in_code = False
    for raw in str(text or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", line):
            continue
        if line.strip().startswith("|") and line.strip().endswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            line = " | ".join(cells)
        line = re.sub(r"^\s*[-*+]\s+", "· ", line)
        line = re.sub(r"^\s*\d+[.)]\s+", "", line)
        for pattern, repl in _MARKDOWN_PATTERNS:
            line = pattern.sub(repl, line)
        lines.append(line)
    # 合并多余空行
    output: list[str] = []
    for line in lines:
        if not line.strip() and (not output or not output[-1].strip()):
            continue
        output.append(line)
    return "\n".join(output).strip()


def normalize_columns(
    columns: list[Any] | None, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    metas: list[dict[str, Any]] = []
    for item in columns or []:
        if isinstance(item, str):
            metas.append({"key": item, "label": item, "type": "string"})
        elif isinstance(item, dict) and item.get("key"):
            metas.append(
                {
                    "key": str(item.get("key")),
                    "label": str(item.get("label") or item.get("key")),
                    "type": str(item.get("type") or "string"),
                    "precision": item.get("precision"),
                }
            )
    if metas:
        return metas
    if rows:
        return [{"key": key, "label": key, "type": "string"} for key in rows[0]]
    return []


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").replace("¥", "").replace("%", ""))
    except (TypeError, ValueError):
        return None


def display_value(value: Any, meta: dict[str, Any]) -> str:
    if value is None or value == "":
        return ""
    kind = meta.get("type")
    precision = meta.get("precision")
    number = _to_float(value)
    if kind == "currency" and number is not None:
        return f"{number:,.2f}"
    if kind == "percent" and number is not None:
        digits = int(precision) if precision is not None else 2
        return f"{number * 100:.{digits}f}%"
    if kind == "number" and number is not None:
        digits = int(precision) if precision is not None else 2
        if digits <= 0:
            return f"{number:,.0f}"
        return f"{number:,.{digits}f}"
    return str(value)


def _safe_text(value: Any) -> str:
    """CSV/Excel 公式注入防护：文本以 = + - @ 开头时加前缀。"""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in {"=", "+", "-", "@"} else text


def _excel_value(value: Any, meta: dict[str, Any]) -> Any:
    if value is None or value == "":
        return ""
    kind = meta.get("type")
    number = _to_float(value)
    if kind in {"currency", "number", "percent"} and number is not None:
        return number
    return _safe_text(value)


def _excel_format(meta: dict[str, Any]) -> str | None:
    kind = meta.get("type")
    digits = meta.get("precision")
    if kind == "currency":
        return "#,##0.00"
    if kind == "percent":
        return "0.00%" if digits is None else "0." + "0" * int(digits) + "%"
    if kind == "number":
        return "#,##0" if digits is not None and int(digits) <= 0 else "#,##0.00"
    if kind == "date":
        return "yyyy-mm-dd"
    return None


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _meta_lines(
    question: str, date_start: str, date_end: str, source_note: str = ""
) -> list[str]:
    lines = []
    if question:
        lines.append(f"问题：{question}")
    period = (
        f"{date_start} ~ {date_end}"
        if date_start and date_end
        else (date_start or date_end or "")
    )
    if period:
        lines.append(f"统计区间：{period}")
    note = " ".join(str(source_note or "").split())
    if note:
        lines.append(f"数据说明：{note}")
    lines.append(f"导出时间：{_now_text()}")
    return lines


def build_csv(
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    source_note: str = "",
) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    if not columns:
        # 纯报告导出：用单列文本承载标题、元信息和结论，避免出现全空 CSV
        clean_report = clean_markdown(report)
        writer.writerow([_safe_text(title or "投放数据")])
        for line in _meta_lines(question, date_start, date_end, source_note):
            writer.writerow([_safe_text(line)])
        for line in clean_report.split("\n"):
            writer.writerow([_safe_text(line)])
        return ("\ufeff" + buffer.getvalue()).encode("utf-8")
    if source_note:
        # 带数据说明的导出把问题/区间/来源/口径写在表头前，便于回看时核对口径
        for line in _meta_lines(question, date_start, date_end, source_note):
            writer.writerow([_safe_text(line)])
        writer.writerow([])
    writer.writerow([column["label"] for column in columns])
    for row in rows:
        writer.writerow(
            [_safe_text(display_value(row.get(column["key"]), column)) for column in columns]
        )
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def build_xlsx(
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    source_note: str = "",
    sheet_title: str = "",
) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title or ("投放数据" if columns else "报告摘要")

    last_col = max(len(columns), 1)
    last_letter = get_column_letter(last_col)

    title_font = Font(name="微软雅黑", size=14, bold=True, color="1F2937")
    meta_font = Font(name="微软雅黑", size=9, color="6B7280")
    header_font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="2563EB")
    thin = Side(style="thin", color="E5E7EB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    sheet.merge_cells(f"A1:{last_letter}1")
    sheet["A1"] = _safe_text(title or "投放数据")
    sheet["A1"].font = title_font
    sheet["A1"].alignment = Alignment(vertical="center")

    meta_lines = _meta_lines(question, date_start, date_end, source_note)
    for index, line in enumerate(meta_lines, start=2):
        sheet.merge_cells(f"A{index}:{last_letter}{index}")
        cell = sheet.cell(row=index, column=1, value=_safe_text(line))
        cell.font = meta_font

    header_row = 2 + len(meta_lines) + 1
    for index, column in enumerate(columns, start=1):
        cell = sheet.cell(row=header_row, column=index, value=_safe_text(column["label"]))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for row_index, row in enumerate(rows, start=header_row + 1):
        for col_index, column in enumerate(columns, start=1):
            cell = sheet.cell(
                row=row_index,
                column=col_index,
                value=_excel_value(row.get(column["key"]), column),
            )
            cell.font = Font(name="微软雅黑", size=9)
            cell.border = border
            number_format = _excel_format(column)
            if number_format:
                cell.number_format = number_format
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center", wrap_text=True)

    sheet.freeze_panes = f"A{header_row + 1}"
    if rows:
        sheet.auto_filter.ref = f"A{header_row}:{last_letter}{header_row + len(rows)}"

    for index, column in enumerate(columns, start=1):
        width = max(
            [len(str(column["label"])) * 2]
            + [
                len(display_value(row.get(column["key"]), column)) * 1.6
                for row in rows[:200]
            ]
        )
        sheet.column_dimensions[get_column_letter(index)].width = min(max(width + 4, 12), 42)

    clean_report = clean_markdown(report)
    if clean_report:
        report_sheet = workbook.create_sheet("分析结论")
        report_sheet.column_dimensions["A"].width = 110
        report_sheet["A1"] = "分析结论"
        report_sheet["A1"].font = Font(name="微软雅黑", size=14, bold=True)
        for index, line in enumerate(clean_report.split("\n"), start=3):
            cell = report_sheet.cell(row=index, column=1, value=_safe_text(line))
            cell.font = Font(name="微软雅黑", size=10)
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _set_docx_font(run, size: float, bold: bool = False) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.font.name = "微软雅黑"
    run.font.size = Pt(size)
    run.font.bold = bold
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")


def _shade_cell(cell, color: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), color)
    tc_pr.append(shading)


def build_docx(
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    source_note: str = "",
) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt

    document = Document()
    section = document.sections[0]
    if len(columns) > 6:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Cm(1.8)
    section.right_margin = Cm(1.8)

    heading = document.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.LEFT
    _set_docx_font(heading.add_run(title or "投放数据"), 18, bold=True)

    for line in _meta_lines(question, date_start, date_end, source_note):
        paragraph = document.add_paragraph()
        _set_docx_font(paragraph.add_run(line), 9)
        paragraph.paragraph_format.space_after = Pt(2)

    clean_report = clean_markdown(report)
    if clean_report:
        document.add_paragraph()
        sub_heading = document.add_paragraph()
        _set_docx_font(sub_heading.add_run("分析结论"), 13, bold=True)
        for line in clean_report.split("\n"):
            if not line.strip():
                document.add_paragraph()
                continue
            paragraph = document.add_paragraph()
            _set_docx_font(paragraph.add_run(line), 10)
            paragraph.paragraph_format.space_after = Pt(3)

    if columns:
        document.add_paragraph()
        table_heading = document.add_paragraph()
        _set_docx_font(table_heading.add_run(f"数据明细（{len(rows)} 行）"), 13, bold=True)

        table = document.add_table(rows=1, cols=len(columns))
        table.style = "Table Grid"
        table.autofit = True
        for index, column in enumerate(columns):
            cell = table.rows[0].cells[index]
            cell.text = ""
            paragraph = cell.paragraphs[0]
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _set_docx_font(paragraph.add_run(column["label"]), 9, bold=True)
            _shade_cell(cell, "DBEAFE")

        for row in rows:
            cells = table.add_row().cells
            for index, column in enumerate(columns):
                value = display_value(row.get(column["key"]), column)
                paragraph = cells[index].paragraphs[0]
                if column.get("type") in {"number", "currency", "percent"}:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                _set_docx_font(paragraph.add_run(value), 8.5)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_pdf(
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    source_note: str = "",
) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import (
        LongTable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        TableStyle,
    )

    font_name = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    except Exception:  # pragma: no cover - 字体异常时退回默认字体
        font_name = "Helvetica"

    page_size = landscape(A4) if len(columns) > 6 else A4
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=title or "投放数据",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CJKTitle",
        parent=styles["Title"],
        fontName=font_name,
        fontSize=18,
        leading=24,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#111827"),
        spaceAfter=8,
    )
    meta_style = ParagraphStyle(
        "CJKMeta",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#6B7280"),
    )
    body_style = ParagraphStyle(
        "CJKBody",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=14,
        wordWrap="CJK",
        spaceAfter=4,
    )
    cell_style = ParagraphStyle(
        "CJKCell",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=6.8 if len(columns) > 8 else 7.6,
        leading=9.5,
        wordWrap="CJK",
    )
    header_style = ParagraphStyle(
        "CJKHeader",
        parent=cell_style,
        fontSize=7.8,
        leading=10,
        textColor=colors.white,
        alignment=TA_LEFT,
    )
    cell_right_style = ParagraphStyle(
        "CJKCellRight",
        parent=cell_style,
        alignment=TA_RIGHT,
    )

    story: list[Any] = [Paragraph(escape(title or "投放数据"), title_style)]
    for line in _meta_lines(question, date_start, date_end, source_note):
        story.append(Paragraph(escape(line), meta_style))
    story.append(Spacer(1, 6))

    clean_report = clean_markdown(report)
    if clean_report:
        story.append(Paragraph("分析结论", ParagraphStyle(
            "CJKSection", parent=body_style, fontSize=12, leading=16, spaceBefore=4
        )))
        for line in clean_report.split("\n"):
            if line.strip():
                story.append(Paragraph(escape(line), body_style))
        story.append(Spacer(1, 6))

    if columns:
        story.append(
            Paragraph(
                f"数据明细（{len(rows)} 行）",
                ParagraphStyle("CJKTableTitle", parent=body_style, fontSize=12, leading=16),
            )
        )
        story.append(Spacer(1, 3))

        header = [Paragraph(escape(column["label"]), header_style) for column in columns]
        data: list[list[Any]] = [header]
        for row in rows:
            cells = []
            for column in columns:
                value = display_value(row.get(column["key"]), column)
                style = cell_style
                if column.get("type") in {"number", "currency", "percent"}:
                    style = cell_right_style
                cells.append(Paragraph(escape(value), style))
            data.append(cells)

        available = document.width
        natural = []
        for column in columns:
            longest = max(
                [len(str(column["label"]))]
                + [len(display_value(row.get(column["key"]), column)) for row in rows[:100]]
            )
            natural.append(max(longest, 5))
        total = sum(natural) or 1
        min_width = 18 * mm if len(columns) <= 8 else 12 * mm
        widths = [max(available * value / total, min_width) for value in natural]
        scale = available / sum(widths)
        widths = [value * scale for value in widths]

        table = LongTable(data, colWidths=widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563EB")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]
            )
        )
        story.append(table)

    def footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(font_name, 8)
        canvas.setFillColor(colors.HexColor("#9CA3AF"))
        canvas.drawRightString(
            doc.pagesize[0] - 14 * mm, 8 * mm, f"第 {doc.page} 页 · ad-agent"
        )
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def build_json(
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    source_note: str = "",
) -> bytes:
    """结构化 JSON：保留元信息、分析结论与明细行，便于程序二次处理。"""
    items: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for column in columns:
            label = str(column["label"] or column["key"])
            value = row.get(column["key"])
            if value is not None and not isinstance(value, (int, float, bool, str, list, dict)):
                value = str(value)
            item[label] = value
        items.append(item)
    payload = {
        "title": title,
        "question": question,
        "date_start": date_start,
        "date_end": date_end,
        "source_note": source_note,
        "exported_at": _now_text(),
        "report": clean_markdown(report),
        "columns": [str(column["label"]) for column in columns],
        "rows": items,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")


def build_export(
    fmt: str,
    *,
    title: str,
    question: str,
    report: str,
    date_start: str,
    date_end: str,
    columns: list[Any] | None,
    rows: list[dict[str, Any]],
    source_note: str = "",
) -> tuple[bytes, str, str]:
    """返回 (文件内容, media_type, 扩展名)。"""
    if fmt not in FORMATS:
        raise ValueError(f"不支持的导出格式：{fmt}")
    metas = normalize_columns(columns, rows)
    kwargs = {
        "title": title,
        "question": question,
        "report": report,
        "date_start": date_start,
        "date_end": date_end,
        "columns": metas,
        "rows": rows,
        "source_note": source_note,
    }
    if fmt == "csv":
        payload = build_csv(
            title, question, report, date_start, date_end, metas, rows, source_note
        )
    elif fmt == "xlsx":
        payload = build_xlsx(**kwargs)
    elif fmt == "json":
        payload = build_json(**kwargs)
    elif fmt == "docx":
        payload = build_docx(**kwargs)
    else:
        payload = build_pdf(**kwargs)
    media_type, ext = FORMATS[fmt]
    return payload, media_type, ext
