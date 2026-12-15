"""数据覆盖状态：追踪码 8a1f5e2b 这类「最新数据是几号」应查库直答，而不是“无法确认”。"""

from datetime import date

from app.core import data_status


def _fake_select(sql, max_rows=None, params=None):
    if "FROM ad_stat AS s JOIN ad_plan" in sql:
        return (
            ["channel", "latest", "total"],
            [
                {"channel": "douyin", "latest": "2026-12-08", "total": 6070},
                {"channel": "kuaishou", "latest": "2026-12-08", "total": 6354},
            ],
        )
    if "FROM ad_stat" in sql:
        return (
            ["started", "latest", "total"],
            [{"started": "2026-09-14", "latest": "2026-12-08", "total": 18960}],
        )
    if "FROM imported_table" in sql:
        return (
            ["table_name", "display_name", "platform", "source_file", "row_count",
             "last_import_at", "created_at", "columns_json"],
            [
                {
                    "table_name": "imp_bilibili",
                    "display_name": "哔哩哔哩投放数据",
                    "platform": "哔哩哔哩",
                    "source_file": "bilibili.xlsx",
                    "row_count": 240,
                    "last_import_at": "2026-12-11 15:52:50",
                    "created_at": "2026-12-11 15:51:54",
                    "columns_json": '[{"name": "stat_date", "type": "DATE"}]',
                }
            ],
        )
    if "`imp_bilibili`" in sql:
        return (
            ["started", "latest", "total"],
            [{"started": "2026-12-08", "latest": "2026-12-10", "total": 240}],
        )
    raise AssertionError(sql)


def test_status_question_detects_coverage_asks():
    assert data_status.is_status_question("数据库里面最新的数据是几号")
    assert data_status.is_status_question("数据更新到哪天了")
    assert data_status.is_status_question("我上传了哪些数据源")
    assert data_status.is_status_question("库里数据到今天了吗")
    assert data_status.is_status_question("数据缺哪几天")


def test_status_question_ignores_metric_analysis():
    # 带指标词的是取数分析，不能走覆盖直答
    assert not data_status.is_status_question("最新的数据里消耗最高的计划是哪个")
    assert not data_status.is_status_question("最近 7 天抖音消耗")
    assert not data_status.is_status_question("上周投产比最差的三个计划")


def test_build_reports_latest_and_gap(monkeypatch):
    monkeypatch.setattr(data_status.db, "execute_select", _fake_select)
    payload = data_status.build(today=date(2026, 12, 14))
    report = payload["report"]

    # 最新数据取各源最大值，并点明来自导入的数据源
    assert "2026-12-10" in report
    assert "哔哩哔哩投放数据" in report
    # 主库滞后的天数与缺口要说清楚，用户才知道补哪几天
    assert "2026-12-08" in report
    assert "12-09 至 12-13" in report
    assert payload["date_end"] == date(2026, 12, 10)


def test_build_table_lists_every_source(monkeypatch):
    monkeypatch.setattr(data_status.db, "execute_select", _fake_select)
    payload = data_status.build(today=date(2026, 12, 14))
    columns = payload["columns"]
    rows = payload["rows"]
    assert columns == ["数据源", "平台", "起始日", "最新日", "行数", "距今天数"]
    # 主库按渠道拆行，导入表各自一行
    assert len(rows) == 3
    assert {row["平台"] for row in rows} == {"抖音", "快手", "哔哩哔哩"}
    bili = next(row for row in rows if row["数据源"] == "哔哩哔哩投放数据")
    assert bili["最新日"] == "2026-12-10"
    assert bili["距今天数"] == 4
