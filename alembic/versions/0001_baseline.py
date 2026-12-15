"""基线：01_schema.sql 的 10 张核心表。

Revision ID: 0001
Revises:
Create Date: 2026-12-15

存量库对齐方式（不重跑 DDL）：
    alembic stamp 0001
"""

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

from alembic import op  # noqa: E402

TABLES = [
    "ad_plan",
    "ad_creative",
    "ad_stat",
    "ad_metric_meta",
    "eval_case",
    "eval_run",
    "chat_session",
    "chat_turn",
    "user_notice",
    "imported_table",
]

# 与 deploy/mysql/init/01_schema.sql 保持一致（列省略处由 0002 漂移迁移补齐）
TABLE_DDLS = [
    """
    CREATE TABLE IF NOT EXISTS ad_plan (
      plan_id        BIGINT PRIMARY KEY,
      plan_name      VARCHAR(64)  NOT NULL,
      channel        VARCHAR(32)  NOT NULL COMMENT '投放渠道: douyin/kuaishou/xiaohongshu',
      budget         DECIMAL(12,2) NOT NULL COMMENT '日预算',
      status         VARCHAR(16)  NOT NULL COMMENT 'running/paused/finished',
      start_date     DATE NOT NULL,
      end_date       DATE NULL,
      created_at     DATETIME DEFAULT CURRENT_TIMESTAMP
    ) COMMENT='投放计划表'
    """,
    """
    CREATE TABLE IF NOT EXISTS ad_creative (
      creative_id    BIGINT PRIMARY KEY,
      plan_id        BIGINT NOT NULL,
      title          VARCHAR(128) NOT NULL,
      video_type     VARCHAR(16) COMMENT '口播/剧情/图文',
      duration_sec   INT,
      created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
      KEY idx_plan (plan_id)
    ) COMMENT='投放创意表'
    """,
    """
    CREATE TABLE IF NOT EXISTS ad_stat (
      stat_date      DATE NOT NULL,
      plan_id        BIGINT NOT NULL,
      creative_id    BIGINT NOT NULL,
      cost           DECIMAL(12,2) NOT NULL DEFAULT 0 COMMENT '消耗',
      impression     INT NOT NULL DEFAULT 0 COMMENT '曝光',
      click          INT NOT NULL DEFAULT 0 COMMENT '点击',
      leads          INT NOT NULL DEFAULT 0 COMMENT '线索数',
      conversion     INT NOT NULL DEFAULT 0 COMMENT '转化数',
      revenue        DECIMAL(12,2) NOT NULL DEFAULT 0 COMMENT '成交金额',
      PRIMARY KEY (stat_date, plan_id, creative_id),
      KEY idx_date (stat_date),
      KEY idx_plan_date (plan_id, stat_date),
      KEY idx_creative_date (creative_id, stat_date)
    ) COMMENT='投放日统计事实表'
    """,
    """
    CREATE TABLE IF NOT EXISTS ad_metric_meta (
      meta_id        INT AUTO_INCREMENT PRIMARY KEY,
      meta_type      VARCHAR(16) NOT NULL COMMENT 'table/metric/dimension',
      meta_key       VARCHAR(64) NOT NULL COMMENT '标识，如 cpl',
      display_name   VARCHAR(64) NOT NULL COMMENT '中文名',
      definition     TEXT NOT NULL COMMENT '口径定义',
      formula        VARCHAR(255) COMMENT '计算式',
      threshold      DECIMAL(10,4) COMMENT '告警阈值',
      threshold_op   VARCHAR(8) COMMENT 'gt/lt',
      table_name     VARCHAR(64),
      embedding      JSON COMMENT '向量（禁止查询）',
      UNIQUE KEY uk_type_key (meta_type, meta_key)
    ) COMMENT='表结构与指标口径元信息'
    """,
    """
    CREATE TABLE IF NOT EXISTS eval_case (
      case_id        INT AUTO_INCREMENT PRIMARY KEY,
      question       TEXT NOT NULL,
      expected_sql   TEXT COMMENT '参考 SQL',
      expected_check VARCHAR(255) NOT NULL COMMENT '断言',
      case_type      VARCHAR(16) NOT NULL COMMENT 'normal/anomaly/unsafe/out_of_scope'
    ) COMMENT='评估用例'
    """,
    """
    CREATE TABLE IF NOT EXISTS eval_run (
      run_id         VARCHAR(32) NOT NULL,
      case_id        INT NOT NULL,
      passed         TINYINT NOT NULL,
      latency_ms     INT,
      sql_text       TEXT,
      error_msg      VARCHAR(512),
      created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY (run_id, case_id)
    ) COMMENT='评估运行记录'
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_session (
      session_id     VARCHAR(64) PRIMARY KEY,
      title          VARCHAR(128) NOT NULL DEFAULT '',
      slots          JSON,
      summary        TEXT,
      summarized_seq INT NOT NULL DEFAULT 0,
      turn_count     INT NOT NULL DEFAULT 0,
      created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
      updated_at     DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) COMMENT='多轮会话上下文'
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_turn (
      turn_id    BIGINT AUTO_INCREMENT PRIMARY KEY,
      session_id VARCHAR(64) NOT NULL,
      seq        INT NOT NULL,
      question   TEXT NOT NULL,
      rewritten  TEXT,
      answer     TEXT,
      sql_text   TEXT,
      intent     VARCHAR(16) DEFAULT '',
      request_id VARCHAR(64) NOT NULL DEFAULT '' COMMENT '追踪码',
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
      UNIQUE KEY uk_session_seq (session_id, seq),
      KEY idx_session_time (session_id, created_at)
    ) COMMENT='多轮会话轮次'
    """,
    """
    CREATE TABLE IF NOT EXISTS user_notice (
      id         BIGINT AUTO_INCREMENT PRIMARY KEY,
      user_id    VARCHAR(64) NOT NULL,
      kind       VARCHAR(32) NOT NULL,
      payload    JSON,
      read_at    DATETIME NULL,
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
      KEY idx_user_time (user_id, created_at)
    ) COMMENT='用户通知'
    """,
    """
    CREATE TABLE IF NOT EXISTS imported_table (
      table_name   VARCHAR(64) PRIMARY KEY COMMENT '恒为 imp_ 前缀',
      display_name VARCHAR(128) NOT NULL DEFAULT '',
      description  TEXT,
      source_file  VARCHAR(255) DEFAULT '',
      row_count    INT NOT NULL DEFAULT 0,
      platform     VARCHAR(64) NOT NULL DEFAULT '',
      last_import_at DATETIME NULL,
      created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
    ) COMMENT='数据导入登记（sql_guard 动态白名单来源）'
    """,
]


def upgrade() -> None:
    for ddl in TABLE_DDLS:
        op.execute(ddl)


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS `{table}`")
