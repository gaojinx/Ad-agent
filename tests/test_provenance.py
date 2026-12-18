from app.core import graph


def test_public_response_exposes_provenance_fields():
    payload = graph.public_response(
        {
            "intent": "in_scope",
            "status": "success",
            "sql": "SELECT SUM(cost) FROM ad_stat WHERE stat_date = '2026-12-16'",
            "sql_tables": ["ad_stat"],
            "date_start": "2026-12-10",
            "date_end": "2026-12-16",
            "data_latest": "2026-12-16",
            "range_note": "按最后可用数据日对齐",
            "report": "结论",
        }
    )
    assert payload["tables_used"] == ["ad_stat"]
    assert payload["data_latest"] == "2026-12-16"
    assert payload["range_note"] == "按最后可用数据日对齐"
    assert payload["date_start"] == "2026-12-10"
    assert payload["date_end"] == "2026-12-16"
