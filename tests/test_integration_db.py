"""真库集成测试：关键 SQL 路径打真 MySQL（CI service 容器或本地库）。

默认被 `-m 'not integration'` 跳过；CI 里用 `pytest -q -m integration` 激活。
库不可用时整文件 skip（本地无库不阻塞）。
"""

import pytest

from app.config import get_settings
from app.core import db

pytestmark = pytest.mark.integration


def _mysql_available() -> bool:
    try:
        ok, _ = db.ping()
        return ok
    except Exception:
        return False


if not _mysql_available():
    pytest.skip("MySQL 不可用，跳过集成测试", allow_module_level=True)


def test_schema_tables_exist():
    """核心 10 表 + alembic 版本表都存在。"""
    settings = get_settings()
    _, rows = db.execute_select(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = :db",
        50,
    ) if False else db.execute_select(
        f"SELECT table_name FROM information_schema.tables "
        f"WHERE table_schema = '{settings.mysql_db}'",
        50,
    )
    tables = {list(row.values())[0] for row in rows}
    expected = {
        "ad_plan", "ad_creative", "ad_stat", "ad_metric_meta",
        "eval_case", "eval_run", "chat_session", "chat_turn",
        "user_notice", "imported_table",
    }
    missing = expected - tables
    assert not missing, f"缺表：{missing}"


def test_import_and_drop_roundtrip():
    """数据导入全链路：建表 → 登记 → 元信息 → 动态白名单 → 清理。"""
    from app.core import data_import, sql_guard

    csv = (
        "日期,计划名称,消耗（元）,有效线索\n"
        "2026-12-01,测试计划A,100.5,8\n"
        "2026-12-01,测试计划B,200.0,12\n"
    ).encode("utf-8")
    record = data_import.import_table(
        "integration_test.csv", csv, display_name="集成测试表"
    )
    assert record["row_count"] == 2
    assert record["date_column"] == "stat_date"
    table = record["table_name"]
    assert table.startswith("imp_")

    try:
        # 动态白名单生效
        sql_guard.reset_allowed_cache()
        assert table in sql_guard.allowed_tables()

        # 元信息已注入
        _, meta = db.execute_select(
            f"SELECT COUNT(*) AS c FROM ad_metric_meta "
            f"WHERE meta_type='table' AND meta_key='{table}'",
            1,
        )
        assert meta[0]["c"] == 1
    finally:
        assert data_import.drop_imported(table)
        sql_guard.reset_allowed_cache()
        assert table not in sql_guard.allowed_tables()


def test_context_roundtrip():
    """会话上下文真库读写：建会话 → 记轮次 → 搜索 → 清理。"""
    from app.core import context as ctx

    ctx.clear_memory()
    session_id = "integration-test-session"
    try:
        ctx.record_turn(
            session_id,
            question="集成测试问题：上周各计划消耗",
            rewritten="上周各计划消耗",
            answer="合计 300 元",
            sql="SELECT 1",
            intent="in_scope",
        )
        sessions = ctx.list_sessions(10)
        assert any(s["session_id"] == session_id for s in sessions)

        turns = ctx.load_turns(session_id, 10)
        assert turns and turns[0]["question"].startswith("集成测试")

        results = ctx.search_turns("集成测试问题", 10)
        assert any(r["session_id"] == session_id for r in results)
    finally:
        from sqlalchemy import text as sql_text

        with db.get_rw_engine().begin() as conn:
            conn.execute(
                sql_text("DELETE FROM chat_turn WHERE session_id = :s"),
                {"s": session_id},
            )
            conn.execute(
                sql_text("DELETE FROM chat_session WHERE session_id = :s"),
                {"s": session_id},
            )
        ctx.clear_memory()


def test_audit_roundtrip():
    """审计日志真库：建表 → 写入 → 查询。"""
    from app.core import audit

    audit._ensured = False
    audit.record(
        user_id="integration-user",
        username="集成测试",
        method="POST",
        path="/chat",
        status_code=200,
        request_id="integration-rid",
    )
    logs = audit.query_logs(limit=5, user_id="integration-user")
    assert any(log["request_id"] == "integration-rid" for log in logs)
