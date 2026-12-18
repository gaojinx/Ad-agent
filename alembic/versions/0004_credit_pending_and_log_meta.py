"""积分增强：模型维度流水字段 + 待结算队列入库。

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17

- app_credit_log 增加 model / prompt_tokens / completion_tokens / weight，支持按模型统计；
- 新增 app_credit_pending：结算失败的扣费队列，request_id 主键幂等，多 worker/容器共享；
- 运行时 ensure_schema 保留幂等兜底（含旧库补列）。
"""

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

import os  # noqa: E402

import sqlalchemy as sa  # noqa: E402

from alembic import op  # noqa: E402

DESTRUCTIVE_TABLES = ("app_credit_pending",)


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


def _add_column(table: str, column: str, ddl: str) -> None:
    if not _column_exists(table, column):
        op.execute(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {ddl}")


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
                f"{table} 里还有 {rows} 行待结算数据，降级会直接删表（待补扣记录会丢）。"
                "确认要丢弃请设置 ALLOW_DESTRUCTIVE_MIGRATION=1 后重跑。"
            )


def upgrade() -> None:
    _add_column("app_credit_log", "model", "VARCHAR(128) NOT NULL DEFAULT ''")
    _add_column("app_credit_log", "prompt_tokens", "BIGINT NOT NULL DEFAULT 0")
    _add_column("app_credit_log", "completion_tokens", "BIGINT NOT NULL DEFAULT 0")
    _add_column("app_credit_log", "weight", "DOUBLE NOT NULL DEFAULT 0")
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_credit_pending (
          request_id      VARCHAR(64) PRIMARY KEY,
          user_id         VARCHAR(40) NOT NULL,
          tokens          BIGINT NOT NULL DEFAULT 0,
          note            VARCHAR(255) NOT NULL DEFAULT '',
          model           VARCHAR(128) NOT NULL DEFAULT '',
          prompt_tokens   BIGINT NOT NULL DEFAULT 0,
          completion_tokens BIGINT NOT NULL DEFAULT 0,
          weight          DOUBLE NOT NULL DEFAULT 0,
          status          VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending',
          attempts        INT NOT NULL DEFAULT 0,
          last_error      VARCHAR(255) NOT NULL DEFAULT '',
          created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                          ON UPDATE CURRENT_TIMESTAMP,
          KEY idx_credit_pending_status (status, created_at)
        ) COMMENT='积分待结算队列（结算失败自动补扣，request_id 幂等）'
    """)


def downgrade() -> None:
    _guard_destructive_downgrade()
    op.execute("DROP TABLE IF EXISTS app_credit_pending")
    for column in ("weight", "completion_tokens", "prompt_tokens", "model"):
        if _column_exists("app_credit_log", column):
            op.execute(f"ALTER TABLE `app_credit_log` DROP COLUMN `{column}`")
