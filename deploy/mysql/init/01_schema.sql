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

-- 会话上下文（app/core/context.py：内存 L1 + 本表 L2 读穿透）
-- 写路径是应用自身的参数化 INSERT（RW 账号）；LLM 生成的 SQL 仍只走只读账号
CREATE TABLE IF NOT EXISTS chat_session (
  session_id     VARCHAR(64) PRIMARY KEY,
  title          VARCHAR(128) NOT NULL DEFAULT '',
  slots          JSON COMMENT '当前生效槽位（渠道/时间/指标等继承链）',
  summary        TEXT COMMENT '旧轮次 LLM 摘要（≤600 字符）',
  summarized_seq INT NOT NULL DEFAULT 0 COMMENT '已摘要到的轮次',
  turn_count     INT NOT NULL DEFAULT 0 COMMENT '累计轮数',
  pinned         TINYINT NOT NULL DEFAULT 0 COMMENT '置顶（服务端持久化）',
  deleted_at     DATETIME NULL DEFAULT NULL COMMENT '移入回收站时间，NULL 表示正常',
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) COMMENT='多轮会话上下文';

CREATE TABLE IF NOT EXISTS chat_turn (
  turn_id    BIGINT AUTO_INCREMENT PRIMARY KEY,
  session_id VARCHAR(64) NOT NULL,
  seq        INT NOT NULL COMMENT '会话内轮次序号',
  question   TEXT NOT NULL COMMENT '用户原句',
  rewritten  TEXT COMMENT '改写后的独立问题（追问槽位替换）',
  answer     TEXT COMMENT '报告文本（≤8000 字）',
  sql_text   TEXT,
  intent     VARCHAR(16) DEFAULT '',
  request_id VARCHAR(64) NOT NULL DEFAULT '' COMMENT '回答追踪码，用于历史回看定位',
  response_json MEDIUMTEXT NULL COMMENT '完整回答响应 JSON（历史回看还原卡片）',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_session_seq (session_id, seq),
  KEY idx_session_time (session_id, created_at)
) COMMENT='多轮会话轮次';

-- 用户界面偏好与提醒去重状态（app/core/preferences.py：按账号持久化，换浏览器不丢）
CREATE TABLE IF NOT EXISTS app_user_preference (
  owner_id   VARCHAR(64) PRIMARY KEY,
  prefs_json MEDIUMTEXT NOT NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) COMMENT='用户界面偏好与提醒去重状态（按账号持久化）';

-- 通知中心（app/core/notices.py：失败 / 异常 / 技能学习提醒按账号持久化）
CREATE TABLE IF NOT EXISTS user_notice (
  id         VARCHAR(64) PRIMARY KEY,
  owner_id   VARCHAR(64) NOT NULL COMMENT '账号 ID',
  kind       VARCHAR(16) NOT NULL DEFAULT 'error' COMMENT 'anomaly/error/skill',
  title      VARCHAR(200) NOT NULL DEFAULT '',
  detail     VARCHAR(500) NOT NULL DEFAULT '',
  read_flag  TINYINT NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_notice_owner_time (owner_id, created_at),
  KEY idx_notice_owner_read (owner_id, read_flag)
) COMMENT='通知中心';

-- 数据导入登记（app/core/data_import.py：sql_guard 动态白名单的唯一来源，表名恒为 imp_ 前缀）
CREATE TABLE IF NOT EXISTS imported_table (
  table_name   VARCHAR(64) PRIMARY KEY COMMENT '恒为 imp_ 前缀',
  display_name VARCHAR(128) NOT NULL DEFAULT '',
  description  TEXT COMMENT '表文档（同步写入 ad_metric_meta，供 NL2SQL 理解）',
  source_file  VARCHAR(255) DEFAULT '',
  row_count    INT NOT NULL DEFAULT 0,
  created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
) COMMENT='数据导入登记';

-- 纠错规则（app/core/corrections.py：用户指出 AI 错误后自动沉淀 / 手动维护，后续按节点注入）
CREATE TABLE IF NOT EXISTS correction_rules (
  id                VARCHAR(40) PRIMARY KEY,
  user_id           VARCHAR(64) NOT NULL DEFAULT '',
  scope             VARCHAR(16) NOT NULL DEFAULT 'user',
  trigger_text      VARCHAR(300) NOT NULL DEFAULT '',
  wrong_behavior    VARCHAR(500) NOT NULL DEFAULT '',
  correct_behavior  VARCHAR(500) NOT NULL,
  examples          VARCHAR(800) NOT NULL DEFAULT '',
  target_node       VARCHAR(32) NOT NULL DEFAULT 'all',
  enabled           TINYINT(1) NOT NULL DEFAULT 1,
  priority          INT NOT NULL DEFAULT 50,
  hit_count         INT NOT NULL DEFAULT 0,
  source            VARCHAR(16) NOT NULL DEFAULT 'auto',
  normalized_hash   CHAR(64) NOT NULL,
  source_session_id VARCHAR(64) NOT NULL DEFAULT '',
  source_request_id VARCHAR(64) NOT NULL DEFAULT '',
  created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  last_used_at      DATETIME NULL,
  deleted_at        DATETIME NULL,
  UNIQUE KEY uq_correction_owner_hash (user_id, normalized_hash),
  KEY idx_correction_owner_active (user_id, deleted_at, enabled, target_node),
  KEY idx_correction_scope (scope, deleted_at, enabled)
) COMMENT='用户级/全局纠错规则';

-- 只读账号由 02_readonly_user.sh 用 .env 里的 MYSQL_USER_RO / MYSQL_PASSWORD_RO 创建，
-- 不要在这里写死密码（改 .env 后 SQL 不会跟着变，会导致后端只读连接失败）。
