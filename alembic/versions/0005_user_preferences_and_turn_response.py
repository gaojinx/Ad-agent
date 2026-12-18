"""用户偏好入库 + 会话轮次完整响应落库。

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17

- 新增 app_user_preference：按账号保存主题/回答模式/侧栏折叠/看板筛选/引导与提醒去重状态；
- chat_turn 增加 response_json：历史会话从数据库还原完整回答卡片（表格、异常、追问、思考过程等）。
"""

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

import os  # noqa: E402

import sqlalchemy as sa  # noqa: E402

from alembic import op  # noqa: E402

DESTRUCTIVE_TABLES = ("app_user_preference",)


def _column_exists(table: str, column: str) -> bool:
    bind = op.get_bind()
    result = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = DATABASE() "
            "AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    ).scalar()
    return bool(result)


def _guard_destructive_downgrade() -> None:
    if os.environ.get("ALLOW_DESTRUCTIVE_MIGRATION") == "1":
        return
    bind = op.get_bind()
    for table in DESTRUCTIVE_TABLES:
        try:
            rows = bind.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar()
        except Exception:
            continue
        if rows:
            raise RuntimeError(
                f"{table} 里还有 {rows} 行用户偏好，降级会直接删表。"
                "确认要丢弃请设置 ALLOW_DESTRUCTIVE_MIGRATION=1 后重跑。"
            )


def upgrade() -> None:
    if not _column_exists("chat_turn", "response_json"):
        op.execute(
            "ALTER TABLE chat_turn ADD COLUMN response_json MEDIUMTEXT NULL "
            "COMMENT '完整回答响应 JSON（历史回看还原卡片）'"
        )
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_user_preference (
          owner_id   VARCHAR(64) PRIMARY KEY,
          prefs_json MEDIUMTEXT NOT NULL,
          updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                     ON UPDATE CURRENT_TIMESTAMP
        ) COMMENT='用户界面偏好与提醒去重状态（按账号持久化）'
    """)


def downgrade() -> None:
    _guard_destructive_downgrade()
    op.execute("DROP TABLE IF EXISTS app_user_preference")
    if _column_exists("chat_turn", "response_json"):
        op.drop_column("chat_turn", "response_json")
