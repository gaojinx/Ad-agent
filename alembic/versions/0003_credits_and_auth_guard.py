"""积分体系正式化：余额 / 流水 / 预扣三张表 + 用户必须改密标记。

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16

此前积分表（app_user_credit / app_credit_log / app_credit_hold）与
app_user.must_change_password 由运行时 ensure 懒建；本迁移把它们正式纳入
Alembic，部署执行 `alembic upgrade head` 即可建好，不依赖首次请求触发。
运行时 ensure 逻辑保留为兜底（幂等、与本迁移不冲突）。
"""

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

import os  # noqa: E402

import sqlalchemy as sa  # noqa: E402

from alembic import op  # noqa: E402

# 这三张表装的是账号积分余额与流水，降级会直接 DROP，有数据时拒绝
DESTRUCTIVE_TABLES = ("app_user_credit", "app_credit_log", "app_credit_hold")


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
                f"{table} 里还有 {rows} 行数据，降级会直接删表（积分余额/流水会丢）。"
                "确认要丢弃请设置 ALLOW_DESTRUCTIVE_MIGRATION=1 后重跑。"
            )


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


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_user_credit (
          user_id              VARCHAR(40) PRIMARY KEY,
          balance_tokens       BIGINT NOT NULL DEFAULT 0,
          total_granted_tokens BIGINT NOT NULL DEFAULT 0,
          total_used_tokens    BIGINT NOT NULL DEFAULT 0,
          updated_at           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                               ON UPDATE CURRENT_TIMESTAMP
        ) COMMENT='用户积分余额（tokens，1 积分 = 10,000 tokens）'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_credit_log (
          id            VARCHAR(40) PRIMARY KEY,
          user_id       VARCHAR(40) NOT NULL,
          kind          VARCHAR(16) NOT NULL COMMENT 'register/grant/deduct',
          delta_tokens  BIGINT NOT NULL,
          balance_after BIGINT NOT NULL,
          operator_id   VARCHAR(40) NOT NULL DEFAULT '',
          operator_name VARCHAR(64) NOT NULL DEFAULT '',
          note          VARCHAR(255) NOT NULL DEFAULT '',
          request_id    VARCHAR(64) NOT NULL DEFAULT '',
          created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
          KEY idx_credit_log_user (user_id, created_at)
        ) COMMENT='积分流水（只记实际扣减/分配金额）'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_credit_hold (
          id              VARCHAR(40) PRIMARY KEY,
          user_id         VARCHAR(40) NOT NULL,
          request_id      VARCHAR(64) NOT NULL DEFAULT '',
          reserved_tokens BIGINT NOT NULL DEFAULT 0,
          status          VARCHAR(16) NOT NULL DEFAULT 'held' COMMENT 'held/settled/released',
          created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                          ON UPDATE CURRENT_TIMESTAMP,
          KEY idx_credit_hold_user (user_id, status),
          KEY idx_credit_hold_req (user_id, request_id, status)
        ) COMMENT='单轮 AI 预扣（冻结）记录，结束时多退少补'
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS app_auth_meta (
          name       VARCHAR(64) PRIMARY KEY,
          applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ) COMMENT='账号体系一次性迁移标记'
    """)
    _add_column(
        "app_user",
        "must_change_password",
        "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '首次登录/重置密码后必须修改密码'",
    )


def downgrade() -> None:
    _guard_destructive_downgrade()
    op.execute("DROP TABLE IF EXISTS app_credit_hold")
    op.execute("DROP TABLE IF EXISTS app_credit_log")
    op.execute("DROP TABLE IF EXISTS app_user_credit")
    if _column_exists("app_user", "must_change_password"):
        op.execute("ALTER TABLE `app_user` DROP COLUMN `must_change_password`")
