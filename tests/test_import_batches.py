"""导入批次记录与一键撤销（进程内存回退 + 假引擎验证 SQL 流程）。"""

import pytest

from app.core import data_import as di
from app.core import fact_sync
from app.core.data_import import DataImportError


class FakeResult:
    def __init__(self, value=None, rows=None, rowcount=0):
        self._value = value
        self._rows = rows or []
        self.rowcount = rowcount

    def all(self):
        return list(self._rows)

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return self._value


class _Ctx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *args):
        return False


class FakeUndoConn:
    def __init__(self, state):
        self.state = state

    def execute(self, sql, params=None):
        sql_text = str(sql)
        if isinstance(params, list):
            # executemany（备份旧行还原）
            self.state.setdefault("inserts", []).append((sql_text, params))
            return FakeResult(rowcount=len(params))
        self.state["sql"].append((sql_text, params))
        if "information_schema" in sql_text:
            column_types = self.state.get("column_types") or {}
            return FakeResult(
                rows=[(col, column_types.get(col, "VARCHAR(32)")) for col in self.state["columns"]]
            )
        if "SELECT row_count FROM imported_table" in sql_text:
            return FakeResult(rows=[{"row_count": self.state["row_count"]}])
        if "SELECT COUNT(*)" in sql_text:
            return FakeResult(value=self.state["remaining"])
        if sql_text.startswith("DELETE FROM `imp_"):
            return FakeResult(rowcount=self.state["delete_rowcount"])
        return FakeResult()


class FakeUndoEngine:
    def __init__(self, state):
        self.state = state

    def begin(self):
        return _Ctx(FakeUndoConn(self.state))


@pytest.fixture()
def memory_batches(monkeypatch):
    monkeypatch.setattr(di, "_ensure_batch_table", lambda: False)
    di.reset_batches_for_tests()
    yield
    di.reset_batches_for_tests()


@pytest.fixture()
def undo_env(monkeypatch):
    monkeypatch.setattr(di, "_ensure_batch_table", lambda: False)
    di.reset_batches_for_tests()
    state = {
        "sql": [],
        "inserts": [],
        "columns": ["stat_date", "platform", "cost", "leads"],
        "column_types": {
            "stat_date": "date",
            "platform": "varchar(64)",
            "cost": "double",
            "leads": "bigint",
        },
        "row_count": 9,
        "remaining": 4,
        "delete_rowcount": 5,
    }
    monkeypatch.setattr(di.db, "get_rw_engine", lambda: FakeUndoEngine(state))
    removed: list[tuple] = []
    monkeypatch.setattr(fact_sync, "remove_source", lambda table, dates=None: removed.append((table, dates)) or 1)
    monkeypatch.setattr(fact_sync, "invalidate_analysis_caches", lambda: None)
    for name in ("reset_allowed_cache",):
        monkeypatch.setattr(di.sql_guard, name, lambda: None)
    for name in ("reset_schema_cache", "reset_date_cache"):
        monkeypatch.setattr(di._nodes, name, lambda: None)
    yield state, removed
    di.reset_batches_for_tests()


def test_batch_lifecycle_can_undo_rules(memory_batches):
    b1 = di.record_import_batch(
        filename="a.xlsx",
        table_name="imp_a",
        display_name="A 表",
        mode="new_table",
        imported_rows=3,
        total_rows=3,
        dates=["2026-12-01"],
        operator="alice",
    )
    items = di.list_import_batches()
    assert len(items) == 1 and items[0]["can_undo"] is True
    assert items[0]["mode_label"] == "新建表" and items[0]["operator"] == "alice"

    # 同表新增一条合并追加批次：新的可撤销，旧的被阻塞
    b2 = di.record_import_batch(
        filename="b.xlsx",
        table_name="imp_a",
        mode="merge_append",
        imported_rows=2,
        replaced_rows=0,
        total_rows=5,
        dates=["2026-12-02"],
    )
    items = di.list_import_batches()
    by_id = {item["id"]: item for item in items}
    assert items[0]["id"] == b2["id"]
    assert by_id[b2["id"]]["can_undo"] is True
    assert by_id[b1["id"]]["can_undo"] is False
    assert "新的导入" in by_id[b1["id"]]["undo_reason"]

    # 合并追加但覆盖过同日期旧数据 → 不可撤销
    b3 = di.record_import_batch(
        filename="c.xlsx",
        table_name="imp_b",
        mode="merge_append",
        imported_rows=2,
        replaced_rows=4,
        total_rows=10,
        dates=["2026-12-03"],
    )
    by_id = {item["id"]: item for item in di.list_import_batches()}
    assert by_id[b3["id"]]["can_undo"] is False
    assert "没有备份快照" in by_id[b3["id"]]["undo_reason"]

    # 覆盖导入不可撤销
    b4 = di.record_import_batch(filename="d.xlsx", table_name="imp_c", mode="replace", imported_rows=1)
    by_id = {item["id"]: item for item in di.list_import_batches()}
    assert by_id[b4["id"]]["can_undo"] is False
    assert "覆盖导入" in by_id[b4["id"]]["undo_reason"]

    # 不同表互不影响
    b5 = di.record_import_batch(filename="e.xlsx", table_name="imp_d", mode="merge_create", imported_rows=1, dates=[])
    by_id = {item["id"]: item for item in di.list_import_batches()}
    assert by_id[b5["id"]]["can_undo"] is True
    assert by_id[b2["id"]]["can_undo"] is True


def test_list_limit_and_unknown_undo(memory_batches):
    for index in range(5):
        di.record_import_batch(filename=f"f{index}.xlsx", table_name=f"imp_t{index}", mode="new_table")
    assert len(di.list_import_batches(limit=3)) == 3
    with pytest.raises(LookupError):
        di.undo_import_batch("ib_missing")


def test_undo_new_table_drops_table_and_clears_source(undo_env):
    state, removed = undo_env
    batch = di.record_import_batch(
        filename="a.xlsx", table_name="imp_a", mode="new_table", imported_rows=3, total_rows=3, dates=["2026-12-01"]
    )
    result = di.undo_import_batch(batch["id"], operator="alice")
    assert result["ok"] is True and result["removed_rows"] == 9 and result["mode"] == "new_table"
    sql_texts = [sql for sql, _params in state["sql"]]
    assert any("SELECT row_count FROM imported_table" in sql for sql in sql_texts)
    assert any(sql.startswith("DROP TABLE IF EXISTS `imp_a`") for sql in sql_texts)
    assert any("DELETE FROM imported_table" in sql for sql in sql_texts)
    assert any("DELETE FROM ad_metric_meta" in sql for sql in sql_texts)
    assert removed == [("imp_a", None)]
    items = di.list_import_batches()
    assert items[0]["undone"] is True and items[0]["can_undo"] is False
    assert items[0]["undo_reason"] == "该批次已撤销"
    with pytest.raises(DataImportError):
        di.undo_import_batch(batch["id"])


def test_undo_merge_append_deletes_dates_and_refreshes_count(undo_env):
    state, removed = undo_env
    batch = di.record_import_batch(
        filename="b.xlsx",
        table_name="imp_a",
        mode="merge_append",
        date_column="stat_date",
        platform="douyin",
        imported_rows=5,
        replaced_rows=0,
        total_rows=9,
        dates=["2026-12-02", "2026-12-03"],
    )
    result = di.undo_import_batch(batch["id"])
    assert result["ok"] is True and result["removed_rows"] == 5
    assert result["dates"] == ["2026-12-02", "2026-12-03"]
    delete_params = [
        params for sql, params in state["sql"] if sql.startswith("DELETE FROM `imp_a`")
    ]
    assert delete_params and delete_params[0]["p"] == "douyin"
    assert delete_params[0]["dates"] == ["2026-12-02", "2026-12-03"]
    assert any("UPDATE imported_table SET row_count" in sql for sql, _ in state["sql"])
    assert removed == [("imp_a", ["2026-12-02", "2026-12-03"])]
    # 批次标记已撤销
    assert di.list_import_batches()[0]["undone"] is True


def test_undo_rejects_blocked_batch(undo_env):
    _state, removed = undo_env
    first = di.record_import_batch(filename="a.xlsx", table_name="imp_a", mode="new_table", imported_rows=1)
    second = di.record_import_batch(
        filename="b.xlsx",
        table_name="imp_a",
        mode="merge_append",
        date_column="stat_date",
        imported_rows=1,
        dates=["2026-12-02"],
    )
    with pytest.raises(DataImportError):
        di.undo_import_batch(first["id"])
    assert removed == []
    # 新批次仍可撤销
    assert di.undo_import_batch(second["id"])["ok"] is True
    # 撤销新批次后，旧批次恢复为“最新活跃”可撤销
    assert di.undo_import_batch(first["id"])["ok"] is True
    assert removed == [("imp_a", ["2026-12-02"]), ("imp_a", None)]


def test_undo_replace_rejected_without_sql(undo_env):
    _state, removed = undo_env
    batch = di.record_import_batch(filename="d.xlsx", table_name="imp_c", mode="replace", imported_rows=2)
    with pytest.raises(DataImportError):
        di.undo_import_batch(batch["id"])
    assert removed == []


def test_merge_append_with_backup_restores_replaced_rows(undo_env, tmp_path, monkeypatch):
    from datetime import date
    from decimal import Decimal

    state, removed = undo_env
    monkeypatch.setattr(di, "_BACKUP_DIR", tmp_path / "import_backups")
    synced: list[str] = []
    monkeypatch.setattr(fact_sync, "sync_table", lambda table: synced.append(table) or {"rows": 2})

    backup = {
        "table_name": "imp_a",
        "platform": "douyin",
        "dates": ["2026-12-02"],
        "columns": ["stat_date", "platform", "cost", "leads", "ghost_col"],
        "rows": [
            {
                "stat_date": date(2026, 12, 2),
                "platform": "douyin",
                "cost": Decimal("12.50"),
                "leads": 3,
                "ghost_col": "ignored",
            },
            {
                "stat_date": date(2026, 12, 2),
                "platform": "douyin",
                "cost": 7.25,
                "leads": 0,
                "ghost_col": None,
            },
        ],
    }
    batch = di.record_import_batch(
        filename="b.xlsx",
        table_name="imp_a",
        mode="merge_append",
        date_column="stat_date",
        platform="douyin",
        imported_rows=5,
        replaced_rows=2,
        total_rows=7,
        dates=["2026-12-02"],
        backup=backup,
    )
    assert di._backup_exists(batch["id"]) is True
    listed = di.list_import_batches()[0]
    assert listed["can_undo"] is True and listed["has_backup"] is True

    result = di.undo_import_batch(batch["id"])
    assert result["ok"] is True
    assert result["removed_rows"] == 5 and result["restored_rows"] == 2
    assert synced == ["imp_a"]
    assert removed == []
    # 还原只插入当前表仍存在的列，数值/整型字段按列类型强转
    insert_sql, insert_params = state["inserts"][0]
    assert insert_sql == (
        "INSERT INTO `imp_a` (`stat_date`, `platform`, `cost`, `leads`) "
        "VALUES (:stat_date, :platform, :cost, :leads)"
    )
    assert len(insert_params) == 2
    assert insert_params[0] == {
        "stat_date": "2026-12-02",
        "platform": "douyin",
        "cost": 12.5,
        "leads": 3,
    }
    assert insert_params[1]["leads"] == 0 and insert_params[1]["cost"] == 7.25
    # 备份快照在撤销成功后清理
    assert di._backup_exists(batch["id"]) is False
    assert di.list_import_batches()[0]["undone"] is True


def test_merge_append_undo_fails_when_backup_corrupt(undo_env, tmp_path, monkeypatch):
    state, removed = undo_env
    monkeypatch.setattr(di, "_BACKUP_DIR", tmp_path / "import_backups")
    batch = di.record_import_batch(
        filename="b.xlsx",
        table_name="imp_a",
        mode="merge_append",
        date_column="stat_date",
        imported_rows=2,
        replaced_rows=2,
        dates=["2026-12-02"],
    )
    # 伪造一个损坏的备份文件：can_undo 会通过存在性检查，但撤销读取时识别为空并拒绝
    di._BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    di._backup_path(batch["id"]).write_text("{not json", encoding="utf-8")
    assert di.list_import_batches()[0]["can_undo"] is True
    with pytest.raises(DataImportError, match="备份快照"):
        di.undo_import_batch(batch["id"])
    assert state["sql"] == [] and removed == []


def test_record_import_batch_never_raises(memory_batches, monkeypatch):
    def boom():
        raise RuntimeError("no db")

    monkeypatch.setattr(di.db, "get_rw_engine", boom)
    # _ensure_batch_table 已被 monkeypatch 为 False，直接走内存分支，不触碰数据库
    batch = di.record_import_batch(filename="x.xlsx", table_name="imp_x", mode="new_table", imported_rows=1)
    assert batch is not None and batch["id"].startswith("ib_")
    assert di.list_import_batches()[0]["table_name"] == "imp_x"


class _DropResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _DropConn:
    def __init__(self, statements):
        self.statements = statements

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))
        if "SELECT 1 FROM imported_table" in str(sql):
            return _DropResult(1)
        return _DropResult(None)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _DropEngine:
    def __init__(self):
        self.statements = []

    def begin(self):
        return _DropConn(self.statements)


def test_drop_imported_removes_source_rows(monkeypatch):
    engine = _DropEngine()
    removed: list[tuple] = []
    monkeypatch.setattr(di.db, "get_rw_engine", lambda: engine)
    monkeypatch.setattr(di.fact_sync, "remove_source", lambda table, dates=None: removed.append((table, dates)) or 6)
    monkeypatch.setattr(di.fact_sync, "invalidate_analysis_caches", lambda: None)
    monkeypatch.setattr(di.sql_guard, "reset_allowed_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_schema_cache", lambda: None)
    monkeypatch.setattr(di._nodes, "reset_date_cache", lambda: None)
    assert di.drop_imported("imp_week") is True
    assert removed == [("imp_week", None)]
    joined = "\n".join(sql for sql, _ in engine.statements)
    assert "DROP TABLE IF EXISTS `imp_week`" in joined
    assert "DELETE FROM imported_table" in joined


def test_remove_source_deletes_all_or_dates(monkeypatch):
    statements: list[tuple] = []

    class _Res:
        def __init__(self, rowcount):
            self.rowcount = rowcount

    class _Conn:
        def execute(self, sql, params=None):
            statements.append((str(sql), params))
            return _Res(3 if "IN (" in str(sql) else 11)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Eng:
        def begin(self):
            return _Conn()

    monkeypatch.setattr(fact_sync.db, "get_rw_engine", lambda: _Eng())
    monkeypatch.setattr(fact_sync, "_ensure_source_column", lambda conn: None)
    monkeypatch.setattr(fact_sync, "invalidate_analysis_caches", lambda: None)
    assert fact_sync.remove_source("imp_week") == 11
    assert fact_sync.remove_source("imp_week", dates=["2026-12-01", "2026-12-02"]) == 3
    sql_all, params_all = statements[0]
    assert sql_all == "DELETE FROM ad_stat WHERE source_table = :s" and params_all == {"s": "imp_week"}
    sql_dates, params_dates = statements[1]
    assert "stat_date IN (:d0, :d1)" in sql_dates
    assert params_dates == {"s": "imp_week", "d0": "2026-12-01", "d1": "2026-12-02"}
    assert fact_sync.remove_source("  ") == 0
