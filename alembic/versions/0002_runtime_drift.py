"""吸收运行时幂等 DDL 漂移：三张整表 + 五处补列。

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15

包含 app_user / user_memory / suggestion_feedback 三张运行时懒建表，
以及 chat_session.owner_id/pinned/deleted_at、ad_stat.source_table、
imported_table.columns_json 等此前靠 ensure_column 补的列。

运行时 ensure 逻辑保留为降级路径（幂等、与本迁移不冲突）。
"""

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

from alembic import op  # noqa: E402
import sqlalchemy as sa  # noqa: E402


def _column_exists(table: str, column: str) -> bool:
    """旧库可能已由运行时逻辑补过列；存在则跳过（迁移保持幂等）。"""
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


def _add_column(table: str, column: str, ddl: str) -> None:
    if not _column_exists(table, column):
        op.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {ddl}")


def upgrade() -> None:
    # --- 三张运行时懒建表（正式化） ---
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_user (
          id            VARCHAR(64) PRIMARY KEY,
          username      VARCHAR(64) NOT NULL UNIQUE,
          password_hash VARCHAR(255) NOT NULL,
          role          VARCHAR(16) NOT NULL DEFAULT 'user' COMMENT 'admin/user',
          status        VARCHAR(16) NOT NULL DEFAULT 'active',
          token_version INT NOT NULL DEFAULT 0,
          created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
          updated_at    DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
          last_login_at DATETIME NULL
        ) COMMENT='登录用户'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS user_memory (
          id                BIGINT AUTO_INCREMENT PRIMARY KEY,
          user_id           VARCHAR(64) NOT NULL,
          content           TEXT NOT NULL,
          normalized_hash   VARCHAR(64) NOT NULL,
          kind              VARCHAR(16) NOT NULL DEFAULT 'fact',
          importance        TINYINT NOT NULL DEFAULT 3,
          embedding         JSON NULL,
          source_session_id VARCHAR(64),
          source_request_id VARCHAR(64),
          created_at        DATETIME DEFAULT CURRENT_TIMESTAMP,
          updated_at        DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
          last_used_at      DATETIME NULL,
          expires_at        DATETIME NULL,
          deleted_at        DATETIME NULL,
          KEY idx_user (user_id, deleted_at),
          UNIQUE KEY uk_hash (user_id, normalized_hash)
        ) COMMENT='用户长期记忆'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS suggestion_feedback (
          id          BIGINT AUTO_INCREMENT PRIMARY KEY,
          request_id  VARCHAR(64) NOT NULL,
          owner_id    VARCHAR(64) NOT NULL DEFAULT '',
          question    TEXT NOT NULL,
          answer      TEXT,
          suggestions JSON,
          rating      TINYINT NOT NULL COMMENT '1=好 0=差',
          reason      VARCHAR(500),
          created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
          KEY idx_owner_time (owner_id, created_at)
        ) COMMENT='回答反馈回流'
    """)

    # --- chat_session 漂移列 ---
    _add_column("chat_session", "owner_id",
                "VARCHAR(64) NOT NULL DEFAULT '' AFTER session_id")
    _add_column("chat_session", "pinned", "TINYINT NOT NULL DEFAULT 0")
    _add_column("chat_session", "deleted_at", "DATETIME NULL")

    # --- ad_stat 漂移列（fact_sync） ---
    _add_column("ad_stat", "source_table", "VARCHAR(64) NULL")

    # --- imported_table 漂移列（数据导入注册表扩展） ---
    _add_column("imported_table", "columns_json",
                "JSON NULL COMMENT '列映射 [{name, original, type}]'")
    _add_column("imported_table", "platform",
                "VARCHAR(64) NOT NULL DEFAULT '' COMMENT '所属平台'")

    # --- suggestion_feedback.owner_id 兜底（旧库可能缺） ---
    _add_column("suggestion_feedback", "owner_id",
                "VARCHAR(64) NOT NULL DEFAULT '' AFTER request_id")

    # --- 索引（存在性不判定，重复创建由 IF NOT EXISTS / 忽略错误处理） ---
    op.execute(
        "ALTER TABLE chat_session ADD KEY idx_chat_session_owner (owner_id)"
        if not _index_exists("chat_session", "idx_chat_session_owner")
        else "SELECT 1"
    )


def _index_exists(table: str, index: str) -> bool:
    bind = op.get_bind()
    result = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() "
            "AND table_name = :t AND index_name = :i"
        ),
        {"t": table, "i": index},
    ).scalar()
    return bool(result)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS suggestion_feedback")
    op.execute("DROP TABLE IF EXISTS user_memory")
    op.execute("DROP TABLE IF EXISTS app_user")
