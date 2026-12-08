CREATE DATABASE IF NOT EXISTS ad_agent DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE ad_agent;

-- 投放计划
CREATE TABLE IF NOT EXISTS ad_plan (
  plan_id        BIGINT PRIMARY KEY,
  plan_name      VARCHAR(64)  NOT NULL,
  channel        VARCHAR(32)  NOT NULL COMMENT '投放渠道: douyin/kuaishou/xiaohongshu',
  budget         DECIMAL(12,2) NOT NULL COMMENT '日预算',
  status         VARCHAR(16)  NOT NULL COMMENT 'running/paused/finished',
  start_date     DATE NOT NULL,
  end_date       DATE NULL,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP
) COMMENT='投放计划表';

-- 创意/作品
CREATE TABLE IF NOT EXISTS ad_creative (
  creative_id    BIGINT PRIMARY KEY,
  plan_id        BIGINT NOT NULL,
  title          VARCHAR(128) NOT NULL,
  video_type     VARCHAR(16) COMMENT '口播/剧情/图文',
  duration_sec   INT,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_plan (plan_id)
) COMMENT='投放创意表';

-- 投放日统计（事实表，核心）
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
) COMMENT='投放日统计事实表';

-- 指标/字段元信息（给 LLM 的知识）
CREATE TABLE IF NOT EXISTS ad_metric_meta (
  meta_id        INT AUTO_INCREMENT PRIMARY KEY,
  meta_type      VARCHAR(16) NOT NULL COMMENT 'table/metric/dimension',
  meta_key       VARCHAR(64) NOT NULL COMMENT '标识，如 cpl',
  display_name   VARCHAR(64) NOT NULL COMMENT '中文名，如 线索成本',
  definition     TEXT NOT NULL COMMENT '口径定义',
  formula        VARCHAR(255) COMMENT '计算式',
  threshold      DECIMAL(10,4) COMMENT '告警阈值',
  threshold_op   VARCHAR(8) COMMENT 'gt/lt',
  table_name     VARCHAR(64),
  embedding      JSON COMMENT '向量',
  UNIQUE KEY uk_type_key (meta_type, meta_key)
) COMMENT='表结构与指标口径元信息';

-- 评估用例（Golden Set）
CREATE TABLE IF NOT EXISTS eval_case (
  case_id        INT AUTO_INCREMENT PRIMARY KEY,
  question       TEXT NOT NULL,
  expected_sql   TEXT COMMENT '参考 SQL，可为空',
  expected_check VARCHAR(255) NOT NULL COMMENT '断言: row_count>0 / value_between:col,min,max / cols:a,b / contains_plan:1003 / blocked / intent:out_of_scope',
  case_type      VARCHAR(16) NOT NULL COMMENT 'normal/anomaly/unsafe/out_of_scope'
) COMMENT='评估用例';

-- 评估运行记录
CREATE TABLE IF NOT EXISTS eval_run (
  run_id         VARCHAR(32) NOT NULL,
  case_id        INT NOT NULL,
  passed         TINYINT NOT NULL,
  latency_ms     INT,
  sql_text       TEXT,
  error_msg      VARCHAR(512),
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (run_id, case_id)
) COMMENT='评估运行记录';

-- 只读账号：Agent 运行时只使用该账号
CREATE USER IF NOT EXISTS 'ad_ro'@'%' IDENTIFIED BY 'ro_pass_123';
GRANT SELECT ON ad_agent.* TO 'ad_ro'@'%';
FLUSH PRIVILEGES;
