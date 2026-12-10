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
