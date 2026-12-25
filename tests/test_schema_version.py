"""schema 版本对账测试：落后/未管理/一致三种状态（sqlite 引擎，方言无关）。"""

from __future__ import annotations

import sqlalchemy as sa

from app.core.schema_version import check_schema_version, code_head_revision, db_revision


def _sqlite_with_version(version: str | None):
    engine = sa.create_engine("sqlite://")
    if version is not None:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(sa.text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
    return engine


def test_code_head_reads_alembic():
    head = code_head_revision()
    assert head, "应能读到 alembic 迁移头"


def test_status_ok_when_up_to_date():
    head = code_head_revision()
    result = check_schema_version(_sqlite_with_version(head))
    assert result == {"code_head": head, "db_head": head, "status": "ok"}


def test_status_behind_when_db_older():
    head = code_head_revision()
    result = check_schema_version(_sqlite_with_version("0001"))
    assert result["status"] == "behind" and result["db_head"] == "0001" and result["code_head"] == head


def test_status_unmanaged_without_alembic_table():
    result = check_schema_version(_sqlite_with_version(None))
    assert result["status"] == "unmanaged" and result["db_head"] is None


def test_db_revision_tolerates_broken_engine():
    class _Broken:
        def connect(self):
            raise RuntimeError("db down")

    assert db_revision(_Broken()) is None
