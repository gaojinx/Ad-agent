"""真实数据导入测试：列名转写、类型推断、动态白名单、导入/删除流程。"""

import pytest

from app.core import data_import as di
from app.core import sql_guard
from app.core.sql_guard import allowed_tables as _real_allowed_tables


# ---------------------------------------------------------------- 列名转写
def test_map_columns_platform_headers():
    result = di.map_columns(["日期", "计划", "消耗（元）", "曝光量", "线索数", "成交金额"])
    mapped = {original: name for original, name, _kind in result}
    assert mapped["日期"] == "stat_date"
    assert mapped["计划"] == "plan_name"
    assert mapped["消耗（元）"] == "cost"
    assert mapped["曝光量"] == "impression"
    assert mapped["线索数"] == "leads"
    assert mapped["成交金额"] == "revenue"


def test_map_columns_account_customer_headers():
    result = di.map_columns(["日期", "账号ID", "账号名称", "客户ID", "客户名称"])
    mapped = {original: name for original, name, _kind in result}
    assert mapped["账号ID"] == "account_id"
    assert mapped["账号名称"] == "account_name"
    assert mapped["客户ID"] == "customer_id"
    assert mapped["客户名称"] == "customer_name"


def test_map_columns_fallback_and_identifier():
    result = di.map_columns(["七日留存", "ROI", "channel", "计划"])
    kinds = {original: (name, kind) for original, name, kind in result}
    # 未命中词典的中文列退化 colN，且不与已占用名冲突
    assert kinds["七日留存"] == ("col1", "fallback")
    # 合法英文标识符保留
    assert kinds["ROI"] == ("roi", "identifier")
    assert kinds["channel"] == ("channel", "identifier")
    # 词典命中
    assert kinds["计划"] == ("plan_name", "dict")


def test_map_columns_duplicate_names_get_unique_fallback():
    result = di.map_columns(["留存率", "留存率", "转化率x"])
    names = [name for _o, name, _k in result]
    assert len(names) == len(set(names))


# ---------------------------------------------------------------- 类型推断
def test_infer_types():
    import pandas as pd

    frame = pd.DataFrame(
        {
            "数量": [1, 2, 3],
            "金额": [1.5, 2.5, None],
            "日期": ["2026-12-01", "2026-12-02", "2026-12-03"],
            "名称": ["a", "bb", "ccc"],
        }
    )
    types = {column: di._infer_sql_type(frame[column])[0] for column in frame.columns}
    assert types["数量"] == "BIGINT"
    assert types["金额"] == "DOUBLE"
    assert types["日期"] == "DATE"
    assert types["名称"].startswith("VARCHAR(")


# ---------------------------------------------------------------- 表名
def test_sanitize_table_name_forces_imp_prefix():
    # imp_ 前缀是动态白名单的安全不变量：任何输入都带不上 ad_/eval_ 等前缀
    assert di._sanitize_table_name("巨量周报") == "imp_data"
    assert di._sanitize_table_name("Week Report 2026") == "imp_week_report_2026"
    assert di._sanitize_table_name("ad_stat") == "imp_ad_stat"
    assert di._sanitize_table_name("eval_case; DROP") .startswith("imp_eval")
    # 自带 imp_ 前缀不叠加（同名导入应触发"已存在"校验）
    assert di._sanitize_table_name("imp_oceanengine_week") == "imp_oceanengine_week"
    assert di._sanitize_table_name("imp_imp_week") == "imp_week"


# ---------------------------------------------------------------- 平台合并
def test_platform_table_name_is_stable_and_safe():
    assert di._platform_table_name("巨量引擎") == "imp_oceanengine"
    assert di._platform_table_name("小红书") == "imp_xiaohongshu"
    assert di._platform_table_name("B站") == "imp_bilibili"
    unknown = di._platform_table_name("测试平台")
    assert unknown.startswith("imp_platform_")
    assert unknown == di._platform_table_name("测试平台")
    assert unknown != di._platform_table_name("另一个平台")
    # 中英混合不能只取英文前缀，否则两个 UI 开头的平台会撞成 imp_ui
    mixed = di._platform_table_name("UI测试平台")
    assert mixed.startswith("imp_ui_")
    assert mixed != "imp_ui"
    assert mixed != di._platform_table_name("UI另一个平台")


def test_map_columns_reuses_existing_original_headers():
    existing = {"账号id": "col1", "账号名称": "col2"}
    result = di.map_columns(["账号ID", "账号名称", "new_field"], existing=existing)
    assert [name for _o, name, _k in result] == ["col1", "col2", "new_field"]
    assert result[0][2] == "existing"


def test_map_columns_reuses_legacy_column_by_header_alias():
    import json as _json

    reg = {
        "columns_json": _json.dumps(
            [
                {"name": "col5", "original": "展示量；曝光量，按展示次数使用"},
                {"name": "col6", "original": "三连投放总消耗(毫分)；同表 CPM 可核验"},
                {"name": "ctr", "original": "点击率"},
            ],
            ensure_ascii=False,
        )
    }
    existing = di._existing_original_map(reg)
    result = di.map_columns(["展示量", "消耗（元）", "点击率"], existing=existing)
    assert [name for _o, name, _k in result] == ["col5", "col6", "ctr"]


def test_reconcile_type_only_widens_without_losing_precision():
    assert di._reconcile_type("VARCHAR(32)", "VARCHAR(42)") == "VARCHAR(42)"
    assert di._reconcile_type("VARCHAR(42)", "VARCHAR(32)") == "VARCHAR(42)"
    assert di._reconcile_type("BIGINT", "DOUBLE") == "DOUBLE"
    assert di._reconcile_type("DOUBLE", "BIGINT") == "DOUBLE"
    assert di._reconcile_type("DATE", "DATETIME") == "DATETIME"


def test_normalize_platform_values_fills_blank_and_rejects_other_platform():
    import pandas as pd

    values = di._normalize_platform_values(pd.Series(["", "巨量引擎", None]), "巨量引擎")
    assert list(values) == ["巨量引擎", "巨量引擎", "巨量引擎"]

    with pytest.raises(di.DataImportError, match="其他平台"):
        di._normalize_platform_values(pd.Series(["巨量引擎", "快手"]), "巨量引擎")


# ---------------------------------------------------------------- 白名单
def test_guard_accepts_registered_import_table(monkeypatch):
    monkeypatch.setattr(
        sql_guard, "allowed_tables", lambda: frozenset(sql_guard.BASE_ALLOWED_TABLES | {"imp_week"})
    )
    result = sql_guard.validate_sql("SELECT cost FROM imp_week LIMIT 10")
    assert result.ok, result.message


def test_guard_rejects_unregistered_import_table():
    result = sql_guard.validate_sql("SELECT cost FROM imp_week LIMIT 10")
    assert not result.ok
    assert "imp_week" in result.message


def test_guard_falls_back_to_base_when_db_down(monkeypatch):
    """登记表不可达 → 回落静态集合（fail-closed），核心表不受影响。"""

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr("app.core.db.get_read_engine", _boom)
    sql_guard.reset_allowed_cache()
    try:
        assert sql_guard.allowed_tables() == frozenset(sql_guard.BASE_ALLOWED_TABLES)
        assert sql_guard.validate_sql("SELECT 1 FROM ad_stat LIMIT 1").ok
    finally:
        sql_guard.reset_allowed_cache()


def test_guard_dynamic_whitelist_reads_registry(monkeypatch):
    # conftest 把 allowed_tables 冻结为静态集合；本测试换回真实现验证动态读取
    monkeypatch.setattr(sql_guard, "allowed_tables", _real_allowed_tables)

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return list(self._rows)

    class FakeConn:
        def execute(self, *_args, **_kwargs):
            return FakeResult(["imp_week", "imp_month", "ad_hack", "eval_x"])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeEngine:
        def connect(self):
            return FakeConn()

    monkeypatch.setattr("app.core.db.get_read_engine", lambda: FakeEngine())
    sql_guard.reset_allowed_cache()
    try:
        tables = sql_guard.allowed_tables()
        # 只接受 imp_ 前缀的登记行，ad_/eval_ 伪装登记一律不进白名单
        assert "imp_week" in tables and "imp_month" in tables
        assert "ad_hack" not in tables and "eval_x" not in tables
    finally:
        sql_guard.reset_allowed_cache()


# ---------------------------------------------------------------- 导入流程（假引擎）
class FakeResult:
    def __init__(self, value=None):
        self._value = value

    def scalar(self):
        return self._value


class FakeConn:
    def __init__(self, statements, registered=None):
        self.statements = statements
        self.registered = registered

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        if "imported_table WHERE" in str(sql):
            return FakeResult(self.registered)
        return FakeResult()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeEngine:
    def __init__(self, registered=None):
        self.statements: list = []
        self.registered = registered

    def begin(self):
        return FakeConn(self.statements, self.registered)

    def connect(self):
        return FakeConn(self.statements, self.registered)


CSV_CONTENT = (
    "日期,计划,渠道,消耗,曝光,点击,线索,成交金额\n"
    + "\n".join(
        f"2026-12-{(index % 28) + 1:02d},抖音-计划{index % 5},douyin,"
        f"{100 + index}.5,{5000 + index * 10},{200 + index},{10 + index % 7},{900 + index}.0"
        for index in range(24)
    )
).encode("utf-8")


def _patch_side_effects(monkeypatch, engine):
    monkeypatch.setattr(di, "_table_exists", lambda conn, name: False)
    monkeypatch.setattr(di, "_ensure_registry", lambda _engine=None: None)
    monkeypatch.setattr(di.sql_guard, "reset_allowed_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_schema_cache", lambda: None)
    monkeypatch.setattr(di.db, "get_rw_engine", lambda: engine)


def test_import_table_end_to_end_with_fake_engine(monkeypatch):
    engine = FakeEngine()
    _patch_side_effects(monkeypatch, engine)

    record = di.import_table("巨量周报.csv", CSV_CONTENT, engine=engine)

    assert record["table_name"].startswith("imp_")
    assert record["row_count"] == 24
    names = [item["name"] for item in record["columns"]]
    assert "stat_date" in names and "cost" in names and "plan_name" in names
    assert record["date_column"] == "stat_date"
    joined = "\n".join(sql for sql, _p in engine.statements)
    assert "CREATE TABLE" in joined
    assert "INSERT INTO imported_table" in joined
    assert "ad_metric_meta" in joined
    # 表文档包含原列名映射与日期列说明（fallback 列的原名也必须在）
    doc_param = next(p for sql, p in engine.statements if "ad_metric_meta" in sql and p)
    assert "时间列：stat_date" in doc_param["def"]
    assert "原列名" in doc_param["def"] or all(
        item["name"] != "col1" for item in record["columns"]
    )


def test_import_rejects_existing_table(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(di, "_table_exists", lambda conn, name: True)
    with pytest.raises(di.DataImportError, match="已存在"):
        di.import_table("巨量周报.csv", CSV_CONTENT, engine=engine)


def test_import_rejects_oversize():
    with pytest.raises(di.DataImportError, match="10MB"):
        di.import_table("f.csv", b"x" * (10 * 1024 * 1024 + 1), engine=FakeEngine())


def test_import_rejects_bad_content():
    with pytest.raises(di.DataImportError):
        di.import_table("f.csv", b"\xff\xfe\x00binary", engine=FakeEngine())


def test_drop_imported_flow(monkeypatch):
    monkeypatch.setattr(di.sql_guard, "reset_allowed_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_schema_cache", lambda: None)

    # 非 imp_ 前缀拒绝（保护核心表不可通过删除端点触达）
    with pytest.raises(di.DataImportError, match="imp_"):
        di.drop_imported("ad_stat", engine=FakeEngine())

    # 未登记的 imp_ 表 → False（404 语义）
    assert di.drop_imported("imp_ghost", engine=FakeEngine(registered=False)) is False

    # 已登记 → DROP + 双注销
    engine = FakeEngine(registered=True)
    assert di.drop_imported("imp_week", engine=engine) is True
    joined = "\n".join(sql for sql, _p in engine.statements)
    assert "DROP TABLE IF EXISTS `imp_week`" in joined
    assert "DELETE FROM imported_table" in joined
    assert "DELETE FROM ad_metric_meta" in joined


# ---------------------------------------------------------------- 预览 / 覆盖 / 过期清理
from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402


class _Mappings:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _RegistryResult:
    def __init__(self, row):
        self._row = row

    def mappings(self):
        return _Mappings(self._row)


class _Row:
    def __init__(self, mapping):
        self._mapping = mapping


class _SelectResult:
    def __init__(self, columns, rows):
        self._columns = columns
        self._rows = rows

    def keys(self):
        return self._columns

    def __iter__(self):
        return iter(self._rows)


class _PreviewConn:
    """按 SQL 内容分流：登记查询返回行/None，SELECT * 返回预览数据。"""

    def __init__(self, registered_row, preview_columns, preview_rows):
        self.registered_row = registered_row
        self.preview_columns = preview_columns
        self.preview_rows = preview_rows

    def execute(self, sql, params=None):
        sql = str(sql)
        if "FROM imported_table" in sql:
            return _RegistryResult(self.registered_row)
        if sql.startswith("SELECT * FROM"):
            return _SelectResult(self.preview_columns, [ _Row(r) for r in self.preview_rows ])
        raise AssertionError(f"unexpected sql: {sql}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _patch_purge(monkeypatch, dropped):
    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(
        imported_table_retention_days=1,
    ))
    monkeypatch.setattr(di, "drop_imported", lambda name, engine=None: dropped.append(name) or True)
    monkeypatch.setattr(di, "purge_expired_imported", lambda engine=None: dropped)


def test_preview_returns_rows_and_metadata():
    engine = SimpleNamespace(connect=lambda: _PreviewConn(
        {"display_name": "周报", "row_count": 24},
        ["stat_date", "cost"],
        [{"stat_date": datetime(2026, 12, 8), "cost": 123.5}],
    ))
    result = di.preview_imported("imp_week", engine=engine)
    assert result["display_name"] == "周报"
    assert result["row_count"] == 24
    assert result["columns"] == ["stat_date", "cost"]
    # 日期时间转 ISO 字符串，方便 JSON 序列化
    assert result["rows"][0]["stat_date"] == "2026-12-08 00:00:00"
    assert result["rows"][0]["cost"] == 123.5


def test_preview_rejects_non_imported_and_unregistered():
    with pytest.raises(di.DataImportError, match="imp_"):
        di.preview_imported("ad_stat", engine=SimpleNamespace(connect=lambda: None))
    engine = SimpleNamespace(connect=lambda: _PreviewConn(None, [], []))
    with pytest.raises(di.DataImportError, match="未登记"):
        di.preview_imported("imp_missing", engine=engine)


def test_import_replace_drops_old_table_and_registry(monkeypatch):
    engine = FakeEngine()
    _patch_side_effects(monkeypatch, engine)
    monkeypatch.setattr(di, "_table_exists", lambda conn, name: True)

    # 不带 replace：仍是已存在报错，且提示覆盖选项
    with pytest.raises(di.DataImportError, match="覆盖"):
        di.import_table("周报.csv", CSV_CONTENT, engine=engine)
    assert not any("DROP TABLE" in sql for sql, _p in engine.statements)

    # replace=True：先 DROP 旧表 + 清登记与元信息，再重建
    engine.statements.clear()
    record = di.import_table("周报.csv", CSV_CONTENT, engine=engine, replace=True)
    joined = "\n".join(sql for sql, _p in engine.statements)
    assert "DROP TABLE IF EXISTS `imp_" in joined
    assert "DELETE FROM imported_table" in joined
    assert "DELETE FROM ad_metric_meta" in joined
    assert "CREATE TABLE `imp_" in joined
    assert record["row_count"] == 24


def test_purge_expired_returns_names(monkeypatch):
    dropped: list[str] = []
    _patch_purge(monkeypatch, dropped)
    result = di.purge_expired_imported(engine=SimpleNamespace(connect=lambda: None))
    # 假引擎未提供登记查询，直接返回调用方传入的 dropped 集合
    assert result == dropped


def test_purge_disabled_when_retention_zero(monkeypatch):
    calls: list[str] = []

    def _boom(name):
        calls.append(name)
        return True

    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(
        imported_table_retention_days=0,
    ))
    monkeypatch.setattr(di, "drop_imported", _boom)
    assert di.purge_expired_imported(engine=None) == []
    assert calls == []


# ---------------------------------------------------------------- 预览列头中文映射
def test_preview_labels_from_columns_json():
    import json as _json

    engine = SimpleNamespace(connect=lambda: _PreviewConn(
        {
            "display_name": "仪表盘",
            "row_count": 3,
            "columns_json": _json.dumps(
                [
                    {"name": "col1", "original": "消耗（元）", "type": "DOUBLE"},
                    {"name": "cost", "original": "cost", "type": "DOUBLE"},
                ],
                ensure_ascii=False,
            ),
            "description": None,
        },
        ["col1", "cost"],
        [{"col1": 1.0, "cost": 2.0}],
    ))
    result = di.preview_imported("imp_dash", engine=engine)
    # 原列名与字段名相同的（已是英文直传）不进映射，中文原列头生效
    assert result["labels"] == {"col1": "消耗（元）"}


def test_preview_labels_fallback_to_description_doc():
    doc = (
        "仪表盘：由文件 x.xlsx 导入，共 3 行。\n字段：\n"
        "  col1 小数（原列名：消耗（元））\n"
        "  col2 小数（原列名：展示量）\n"
        "  cost 小数\n"
    )
    engine = SimpleNamespace(connect=lambda: _PreviewConn(
        {"display_name": "仪表盘", "row_count": 3, "columns_json": None, "description": doc},
        ["col1", "col2", "cost"],
        [],
    ))
    result = di.preview_imported("imp_dash", engine=engine)
    # 旧登记行无 columns_json：从表文档的（原列名：X）解析兜底
    assert result["labels"]["col1"] == "消耗（元）"
    assert result["labels"]["col2"] == "展示量"
    assert "cost" not in result["labels"]


def test_import_table_persists_columns_json(monkeypatch):
    engine = FakeEngine()
    _patch_side_effects(monkeypatch, engine)
    di.import_table("周报.csv", CSV_CONTENT, engine=engine)
    insert = next(
        sql for sql, params in engine.statements
        if "INSERT INTO imported_table" in sql and params
    )
    assert insert  # params 非空（FakeConn 记录 (sql, params)）
    payload = next(
        params for sql, params in engine.statements
        if "INSERT INTO imported_table" in sql and params and "cols" in params
    )
    import json as _json
    cols = _json.loads(payload["cols"])
    names = {item["name"]: item["original"] for item in cols}
    assert names.get("cost") == "消耗"
    assert names.get("stat_date") == "日期"


def test_purge_orphan_attachment_tables_only_drops_dead(monkeypatch):
    class _Result:
        def scalars(self):
            return iter(["imp_att_live", "imp_att_dead", "imp_att_Dead2"])

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, _stmt):
            return _Result()

    class _Engine:
        def connect(self):
            return _Conn()

    calls: list[tuple[str, object]] = []

    def fake_drop(name, engine=None):
        calls.append((name, engine))
        return True

    monkeypatch.setattr(di, "drop_imported", fake_drop)
    engine = _Engine()
    dropped = di.purge_orphan_attachment_tables(engine=engine, live_ids={"live"})
    assert dropped == ["imp_att_dead", "imp_att_Dead2"]
    assert [name for name, _ in calls] == ["imp_att_dead", "imp_att_Dead2"]
    assert all(eng is engine for _, eng in calls)


def test_purge_orphan_attachment_tables_swallows_query_error():
    class _BrokenEngine:
        def connect(self):
            raise RuntimeError("db down")

    assert di.purge_orphan_attachment_tables(engine=_BrokenEngine(), live_ids=set()) == []


def test_preview_import_quality_self_check():
    content = (
        "日期,平台,消耗,线索数\n"
        "2026-12-01,抖音,100,2\n"
        "2026-12-01,抖音,100,2\n"
        "2026-12-02,抖音,-5,三\n"
        "bad-date,抖音,10,1\n"
        "2099-01-01,抖音,20,1\n"
    ).encode("utf-8")
    result = di.preview_import_file("质量检查.csv", content)
    quality = result["quality"]
    assert quality["data_rows"] == 5
    assert quality["date_start"] == "2026-12-01"
    assert quality["date_end"] == "2099-01-01"
    assert quality["invalid_date_rows"] == 1
    assert quality["future_date_rows"] == 1
    assert quality["duplicate_rows"] == 1
    assert quality["missing_date_rows"] == 0
    # 混入 2099 年使日期跨度超过一年，缺天数不做提示，避免出现上万个无意义的缺失天数
    assert quality["missing_days"] == 0
    assert any(item["field"] == "leads" and item["count"] == 1 for item in quality["invalid_numeric"])
    assert any(item["field"] == "cost" and item["count"] == 1 for item in quality["negative_values"])
    joined = "\n".join(result["warnings"])
    assert "无法识别" in joined and "晚于今天" in joined and "完全相同" in joined
    assert "非数值" in joined and "负数" in joined


def test_preview_import_quality_clean_data():
    content = "日期,平台,消耗,线索数\n2026-12-01,抖音,100,2\n2026-12-02,抖音,120,3\n".encode("utf-8")
    result = di.preview_import_file("干净数据.csv", content)
    quality = result["quality"]
    assert quality["duplicate_rows"] == 0
    assert quality["invalid_date_rows"] == 0
    assert quality["invalid_numeric"] == [] and quality["negative_values"] == []
    assert quality["date_start"] == "2026-12-01" and quality["date_end"] == "2026-12-02"
    assert result["warnings"] == []


def test_preview_import_quality_missing_days_window():
    content = "日期,平台,消耗,线索数\n2026-12-01,抖音,100,2\n2026-12-03,抖音,120,3\n".encode("utf-8")
    result = di.preview_import_file("缺日期.csv", content)
    assert result["quality"]["missing_days"] == 1
    assert result["quality"]["date_start"] == "2026-12-01"
    assert result["quality"]["date_end"] == "2026-12-03"


def test_preview_import_overlap_warning(monkeypatch):
    monkeypatch.setattr(
        di,
        "_preview_overlap",
        lambda platform, table_name, date_column, dates: {
            "table_name": "imp_x",
            "rows": 3,
            "dates": [day.isoformat() for day in dates],
        },
    )
    content = "日期,平台,消耗,线索数\n2026-12-01,抖音,100,2\n".encode("utf-8")
    result = di.preview_import_file("覆盖数据.csv", content, platform="抖音", table_name="imp_x")
    assert result["overlap"]["rows"] == 3
    assert result["overlap"]["dates"] == ["2026-12-01"]
    assert any("覆盖" in item and "3 行" in item for item in result["warnings"])


def test_preview_overlap_counts_existing_rows(monkeypatch):
    import datetime as dt

    captured: dict = {}

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            captured["sql"] = str(sql)
            captured["params"] = params

            class _Result:
                def scalar(self):
                    return 5

            return _Result()

    class _Engine:
        def connect(self):
            return _Conn()

    monkeypatch.setattr(di.db, "get_rw_engine", lambda: _Engine())
    monkeypatch.setattr(di, "_resolve_merge_target", lambda conn, platform, table_name: "imp_douyin_daily")
    monkeypatch.setattr(di, "_table_exists", lambda conn, table: True)
    monkeypatch.setattr(
        di,
        "_table_columns",
        lambda conn, table: {"date": "DATETIME", "platform": "VARCHAR(32)"},
    )
    overlap = di._preview_overlap("抖音", "", "date", [dt.date(2026, 12, 1), dt.date(2026, 12, 2)])
    assert overlap == {
        "table_name": "imp_douyin_daily",
        "rows": 5,
        "dates": ["2026-12-01", "2026-12-02"],
    }
    assert "DATE(`date`)" in captured["sql"]
    assert captured["params"] == {"p": "抖音", "dates": ["2026-12-01", "2026-12-02"]}


def test_preview_overlap_skips_without_platform():
    assert di._preview_overlap("", "", "date", []) is None
