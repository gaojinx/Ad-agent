import json
from io import BytesIO

import pytest

from app.core import audit


def _row(**overrides):
    row = {
        "id": 1,
        "user_id": "u1",
        "username": "admin",
        "method": "POST",
        "path": "/chat",
        "action": "chat",
        "status_code": 200,
        "request_id": "REQ-1",
        "detail": {"ok": True, "note": "中文"},
        "created_at": "2026-12-17 10:00:00",
    }
    row.update(overrides)
    return row


def test_export_csv_has_bom_header_and_rows():
    text = audit.export_csv([_row()])
    assert text.startswith("\ufeff时间,用户,账号ID,动作,方法,路径,状态码,追踪码,详情\r\n")
    assert "admin" in text
    assert "REQ-1" in text
    assert '"note"' in text and "中文" in text


def test_export_csv_escapes_formula_injection_and_handles_none():
    text = audit.export_csv(
        [
            _row(
                username="=HYPERLINK(\"http://evil\")",
                path="+cmd",
                detail="not-a-dict",
            )
        ]
    )
    lines = text.lstrip("\ufeff").split("\r\n")
    assert len(lines) == 3  # header + 1 row + trailing empty
    assert "'=HYPERLINK" in lines[1]
    assert "'+cmd" in lines[1]
    assert "not-a-dict" in lines[1]
    assert audit.export_csv([]).lstrip("\ufeff") == (
        "时间,用户,账号ID,动作,方法,路径,状态码,追踪码,详情\r\n"
    )


def test_export_json_keeps_fields_and_parses_detail():
    text = audit.export_json(
        [
            _row(detail='{"ok": true, "note": "中文"}'),
            _row(id=2, detail=None, status_code=None),
        ]
    )
    payload = json.loads(text)
    assert payload["count"] == 2
    first = payload["items"][0]
    assert first["username"] == "admin"
    assert first["action"] == "chat"
    assert first["status_code"] == 200
    assert first["request_id"] == "REQ-1"
    assert first["detail"] == {"ok": True, "note": "中文"}
    assert payload["items"][1]["detail"] is None
    assert payload["items"][1]["status_code"] == 0


def test_export_xlsx_has_sheet_header_and_rows():
    from openpyxl import load_workbook

    data = audit.export_xlsx([_row(username="=HYPERLINK(\"http://evil\")")])
    workbook = load_workbook(BytesIO(data))
    sheet = workbook.active
    assert sheet.title == "审计记录"
    values = [list(row) for row in sheet.iter_rows(values_only=True)]
    flat = [str(cell) for row in values for cell in row if cell is not None]
    assert "操作审计记录" in flat
    assert any("时间" in row and "追踪码" in row and "详情" in row for row in values)
    assert any("REQ-1" in row for row in values)
    # 公式注入防护：以 = 开头的文本前置单引号
    assert any(str(cell).startswith("'=HYPERLINK") for row in values for cell in row if cell)


def test_audit_export_endpoint_returns_xlsx_and_json(monkeypatch):
    from app import main

    monkeypatch.setattr(audit, "query_logs", lambda *args, **kwargs: [_row()])
    xlsx_resp = main.audit_export(
        limit=100,
        user_id="",
        path_prefix="",
        action="",
        keyword="",
        format="xlsx",
    )
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.media_type == audit.EXPORT_FORMATS["xlsx"][0]
    assert xlsx_resp.headers["content-disposition"].endswith('.xlsx"')
    assert xlsx_resp.body[:2] == b"PK"

    json_resp = main.audit_export(
        limit=100,
        user_id="",
        path_prefix="",
        action="",
        keyword="",
        format="json",
    )
    assert json_resp.status_code == 200
    assert json_resp.media_type == "application/json; charset=utf-8"
    assert json_resp.headers["content-disposition"].endswith('.json"')
    assert json.loads(json_resp.body.decode("utf-8"))["items"][0]["request_id"] == "REQ-1"


def test_audit_export_endpoint_rejects_unknown_format(monkeypatch):
    from fastapi import HTTPException

    from app import main

    monkeypatch.setattr(audit, "query_logs", lambda *args, **kwargs: [])
    with pytest.raises(HTTPException) as exc_info:
        main.audit_export(
            limit=100,
            user_id="",
            path_prefix="",
            action="",
            keyword="",
            format="xml",
        )
    assert exc_info.value.status_code == 400


def test_audit_export_endpoint_returns_csv(monkeypatch):
    from app import main

    monkeypatch.setattr(audit, "query_logs", lambda *args, **kwargs: [_row()])
    resp = main.audit_export(
        limit=100,
        user_id="",
        path_prefix="",
        action="",
        keyword="",
    )
    assert resp.status_code == 200
    assert resp.media_type == "text/csv; charset=utf-8"
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-export-count"] == "1"
    body = resp.body.decode("utf-8-sig")
    assert body.startswith("时间,用户")
    assert "REQ-1" in body
