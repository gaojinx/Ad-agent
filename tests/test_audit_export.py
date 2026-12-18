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
