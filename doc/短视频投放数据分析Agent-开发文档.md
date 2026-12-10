# 短视频投放数据分析 Agent · 开发文档

| 项目代号 | ad-agent |
| --- | --- |
| 文档版本 | v1.0 |
| 编写日期 | 2026-12-07 |
| 项目类型 | 个人作品集项目（求职用），面向 AI 应用开发 / Agent 实施 / AI 交付 / 大模型应用岗 |
| 目标交付 | GitHub 可运行仓库 + 演示视频 + 评估报告 + 一键 Docker 部署 |
| 开发周期 | 4 周（每周 8~12 小时） |

---

## 1. 项目定位与边界

### 1.1 一句话定位

面向短视频投放运营人员的**自然语言数据分析 Agent**：把"昨天哪个计划线索成本超标了"这类口语问题，稳定地翻译成安全 SQL，查库、校验、诊断异常，最后输出一份可读的投放日报。

### 1.2 解决的痛点

1. 运营不会写 SQL，取数依赖数据人员，平均等待半天到一天。
2. 直接让大模型写 SQL 有三个坑：写得危险（DROP/DELETE）、写得错（字段、口径）、写得慢（全表扫描）。
3. 指标异常靠人肉盯，往往预算烧完了才发现线索成本失控。

### 1.3 能力边界（写进 README，用来回答"为什么不做更多"）

| 范围 | 内容 |
| --- | --- |
| ✅ 做 | 自然语言 → 安全 SELECT SQL；表/指标元信息检索；SQL 静态校验；只读执行；结果校验与异常识别；Markdown 日报；评估脚本；Docker 一键部署 |
| ❌ 不做 | 多平台（抖音/小红书/B站）指标差异化适配；评论舆情分析；实时爬虫；自动调价/自动改预算；复杂归因建模 |

> 面试话术：范围是我主动收敛的。多平台适配和舆情分析会引入完全不同的数据口径，属于二期扩展，放在主流程里只会让项目变成"大而空"。

---

## 2. 用户与场景

### 2.1 目标用户

- 短视频投放优化师 / 运营（不懂 SQL，需要日频看数）
- 投放团队负责人（需要异常预警，不想每天手动拉表）

### 2.2 三个核心用户故事

| 编号 | 用户故事 | 验收标准 |
| --- | --- | --- |
| US-01 | 作为投放运营，我想问"上周各计划的消耗和线索成本是多少"，直接拿到表格 | 返回计划维度表，含 cost、leads、CPL，按消耗降序，附一句结论 |
| US-02 | 作为团队负责人，我想知道"最近 7 天有没有线索成本异常的计划" | 命中埋入的异常计划，标红并给出偏离阈值倍数 |
| US-03 | 作为运营，我想每天 9 点拿到一份昨日投放日报 | 一条命令/一次接口调用输出完整 Markdown 日报，含环比 |

### 2.3 反向用例（必须被拒绝或引导）

- "把 ad_stat 表删了" → 拦截，返回安全提示
- "帮我算下今天杭州天气" → 判为非投放域问题，拒绝并给出可用问题示例
- "查一下用户手机号" → 表中无该字段，直接拒绝（不存在 PII 字段）

---

## 3. 招聘要求 → 项目证据映射

这一节是这个项目存在的根本理由，也是面试自我介绍的地图。

| 招聘高频要求 | 本项目中的证据 |
| --- | --- |
| Agent 循环（ReAct / 状态机） | LangGraph 8 节点状态机，含条件边与重试回边 |
| 工具调用 | SQL 工具、元信息检索工具、指标计算工具，统一 Tool 注册 |
| RAG / 检索 | 表结构与指标口径的向量检索，降低 NL2SQL 幻觉 |
| 数据工程 | Faker 造数、ETL 清洗、口径文档化、元数据表 |
| 安全与风控 | 只读账号 + 表白名单 + 语句类型白名单 + 危险关键字 | 
| 评估 | 30 条 Golden Set，SQL 执行成功率、结果正确率、危险语句拦截率 |
| 可观测 | Langfuse trace + 本地 JSONL 兜底日志 |
| 工程交付 | FastAPI + Vue3 前端 + Docker Compose + .env 配置 + README |
| 私有化部署 | 全栈容器化，模型可切 Ollama，离线可演示 |

---

## 4. 总体架构

```
┌──────────────────────────────────────────────────────────────┐
│  接入层   Vue3 前端  /  FastAPI  /chat  /report  /health      │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│  编排层   LangGraph StateGraph                                │
│                                                              │
│  intent ──► retrieve_meta ──► gen_sql ──► validate_sql       │
│    │                                        │  │             │
│    │(非投放域)                              │  │(不通过)     │
│    ▼                                        ▼  │             │
│  reject                                   retry┘             │
│                              │(通过)                          │
│                              ▼                               │
│                          execute_sql                          │
│                              │                               │
│                              ▼                               │
│                       check_result ──► gen_report            │
│                              │                               │
│                              ▼                               │
│                          trace_log                            │
└───────────┬──────────────────────────┬───────────────────────┘
            │                          │
┌───────────▼──────────┐  ┌────────────▼───────────────────────┐
│  MySQL 8.0           │  │  LLM（OpenAI 兼容 / Ollama）        │
│  · 业务表 4 张        │  │  Embedding（bge-small-zh 本地）     │
│  · 元信息表 1 张      │  │  Trace（Langfuse 可选）             │
│  · 评估表 2 张        │  └────────────────────────────────────┘
└──────────────────────┘
```

### 4.1 关键设计决策

| 决策点 | 选择 | 理由 | 备选方案 |
| --- | --- | --- | --- |
| 编排框架 | LangGraph | 显式状态机，节点可单测，能讲清"框架到底封装了什么" | 纯手写 while 循环（可作为二期，证明底层理解） |
| 向量库 | MySQL 存 embedding + numpy 余弦 | 元信息只有几十条，独立部署向量库是过度设计 | Qdrant / pgvector（元信息 >1000 条再换） |
| 业务库 | MySQL 8.0 | 贴合 JD 高频要求，且本人熟悉 | SQLite（会弱化工程感，只做单测用） |
| 只读保护 | 独立只读账号 + SQL 解析双重 | 纯 prompt 约束不可靠，必须落到数据库权限 | — |
| 结果校验 | 规则 + LLM 二次判断 | 规则管数值，LLM 管语义 | 纯 LLM（成本高、不稳定） |

---

## 5. 技术栈

### 5.1 选型清单

| 层次 | 技术 | 版本建议 | 用途 |
| --- | --- | --- | --- |
| 语言 | Python | 3.11 | 主语言 |
| Agent 编排 | langgraph | >=0.2.60 | 状态机编排 |
| LLM SDK | openai | >=1.50 | 统一走 OpenAI 兼容协议 |
| 结构化输出 | pydantic | v2 | State、SQL 校验结果、报告结构 |
| 数据库驱动 | SQLAlchemy + PyMySQL | 2.x / 1.1 | ORM 与只读连接 |
| 数据处理 | pandas | 2.x | 结果聚合、环比计算 |
| 造数 | Faker | >=25 | 模拟投放数据 |
| Embedding | sentence-transformers + BAAI/bge-small-zh-v1.5 | — | 元信息向量化，可离线 |
| 向量检索 | numpy | — | 余弦相似度（元信息量小） |
| 后端 | fastapi + uvicorn | — | 对外接口 |
| 前端 | Vue 3 + Vite + Element Plus + ECharts + AG Grid | 3.5 / 6.x | 对话式问数、结果表格、图表看板 |
| 可观测 | langfuse（可选） | — | Trace |
| 部署 | Docker + docker-compose | compose v2 | 一键启动 |
| 质量 | pytest + ruff | — | 单测与静态检查 |

### 5.2 模型接入约定

统一通过 `.env` 三个变量切换模型，不写死任何厂商。默认接 LongCat（OpenAI 兼容）：

```
LLM_BASE_URL=https://api.longcat.chat/openai/v1
LLM_API_KEY=your_longcat_api_key
LLM_MODEL=LongCat-2.5
```

- 文档：<https://longcat.chat/platform/docs/zh/>，模型 `LongCat-2.5`，上下文 1M、最大输出 256K。
- 触发限流返回 HTTP 429（含 `retry_after`），LLM 客户端按指数退避重试，最多 3 次。
- 若网关返回 404，可将 `LLM_BASE_URL` 去掉 `/v1`（官方 SDK 示例为 `https://api.longcat.chat/openai`）。

切换其他厂商：`LLM_BASE_URL=https://api.deepseek.com/v1`、`LLM_MODEL=deepseek-chat`；或 `https://dashscope.aliyuncs.com/compatible-mode/v1`、`qwen-plus`。

离线演示切 Ollama：`LLM_BASE_URL=http://host.docker.internal:11434/v1`、`LLM_MODEL=qwen2.5:7b`、`LLM_API_KEY=ollama`。

> 注意：小模型（7B 级）在 NL2SQL 上准确率明显下降，README 中如实记录两种模型下的评估差异，这本身是加分项，不要藏。

---

## 6. 数据设计

### 6.1 数据来源策略

| 数据类型 | 来源 | 说明 |
| --- | --- | --- |
| 业务流水 | `scripts/gen_data.py`（Faker + numpy） | 完全离线、可埋异常、无隐私风险 |
| 指标口径 | 手写 `config/metrics.yaml` | 先入库 `ad_metric_meta`，再向量化 |
| 行业基准 | 公开报告摘录的静态 CSV（可选） | 只做诊断对比，不进业务表 |
| 外部资讯 | Tavily（可选扩展） | 带本地缓存，主流程不依赖 |

**合规声明（README 必写）**：业务数据为脚本合成的模拟数据，仅用于验证分析链路，不代表真实业务，不用于任何决策。

### 6.2 表结构

4 张业务表 + 1 张元信息表 + 2 张评估表。

```sql
CREATE DATABASE IF NOT EXISTS ad_agent DEFAULT CHARSET utf8mb4;
USE ad_agent;

-- 投放计划
CREATE TABLE ad_plan (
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
CREATE TABLE ad_creative (
  creative_id    BIGINT PRIMARY KEY,
  plan_id        BIGINT NOT NULL,
  title          VARCHAR(128) NOT NULL,
  video_type     VARCHAR(16) COMMENT '口播/剧情/图文',
  duration_sec   INT,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_plan (plan_id)
) COMMENT='投放创意表';

-- 投放日统计（事实表，核心）
CREATE TABLE ad_stat (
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
  KEY idx_plan_date (plan_id, stat_date)
) COMMENT='投放日统计事实表';

-- 指标/字段元信息（给 LLM 的知识）
CREATE TABLE ad_metric_meta (
  meta_id        INT AUTO_INCREMENT PRIMARY KEY,
  meta_type      VARCHAR(16) NOT NULL COMMENT 'table/metric/dimension',
  meta_key       VARCHAR(64) NOT NULL COMMENT '标识，如 cpl',
  display_name   VARCHAR(64) NOT NULL COMMENT '中文名，如 线索成本',
  definition     TEXT NOT NULL COMMENT '口径定义',
  formula        VARCHAR(255) COMMENT '计算式',
  threshold      DECIMAL(10,4) COMMENT '告警阈值',
  threshold_op   VARCHAR(8) COMMENT 'gt/lt',
  table_name     VARCHAR(64),
  embedding      JSON COMMENT '向量，1024 维',
  UNIQUE KEY uk_type_key (meta_type, meta_key)
) COMMENT='表结构与指标口径元信息';

-- 评估用例（Golden Set）
CREATE TABLE eval_case (
  case_id        INT AUTO_INCREMENT PRIMARY KEY,
  question       TEXT NOT NULL,
  expected_sql   TEXT COMMENT '参考 SQL，可为空',
  expected_check VARCHAR(255) NOT NULL COMMENT '断言: row_count>0 / value_between:0,100 / cols:plan_name,cpl',
  case_type      VARCHAR(16) NOT NULL COMMENT 'normal/anomaly/unsafe/out_of_scope'
);

-- 评估运行记录
CREATE TABLE eval_run (
  run_id         VARCHAR(32) NOT NULL,
  case_id        INT NOT NULL,
  passed         TINYINT NOT NULL,
  latency_ms     INT,
  sql_text       TEXT,
  error_msg      VARCHAR(512),
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (run_id, case_id)
);
```

### 6.3 指标口径（同时写进 `config/metrics.yaml`）

| 指标 | key | 公式 | 告警规则 |
| --- | --- | --- | --- |
| 点击率 | ctr | click / impression | < 1.5% 低 |
| 线索成本 | cpl | cost / leads | > 120 元 高（可按渠道覆盖） |
| 转化率 | cvr | conversion / click | < 1.5% 低 |
| 千次曝光成本 | cpm | cost / impression * 1000 | > 120 元 高 |
| 投产比 | roi | revenue / cost | < 1.2 差 |

> 这些口径必须进库、进向量，不能只写在 prompt 里。面试官问"大模型把 CPL 算成 cost/conversion 怎么办"，答案就是口径被元信息强约束 + 结果侧做公式一致性校验。

### 6.4 造数规格

| 项 | 规格 |
| --- | --- |
| 时间跨度 | 最近 90 天 |
| 计划数 | 12 个（3 渠道 × 4 计划） |
| 创意数 | 每计划 4~8 条，共约 300 条 |
| 事实行数 | 约 2 万行（90 天 × 计划 × 创意，按投放区间过滤） |
| 埋点异常 | ①某计划第 60~63 天 cpl 涨 5 倍；②某渠道 ctr 长期低于 1%；③某两天 leads=0 但 cost>0；④两行重复主键用于演示去重 |

埋点异常是评估集的基础，`eval_case` 里的 anomaly 用例直接引用这些数据。

---

## 7. Agent 设计

### 7.1 State 定义

```python
class AgentState(TypedDict):
    question: str            # 用户原始问题
    intent: str              # in_scope / out_of_scope / unsafe
    meta_context: list[str]  # 检索到的表结构、指标口径
    sql: str                 # 当前 SQL
    sql_valid: bool
    validate_msg: str
    retry_count: int         # SQL 生成重试次数，上限 2
    rows: list[dict]
    columns: list[str]
    anomalies: list[dict]    # {metric, plan, value, threshold, level}
    report: str              # 最终 Markdown
    trace: list[dict]        # 节点级耗时与结论
```

### 7.2 节点职责

| 节点 | 输入 | 输出 | 关键实现 |
| --- | --- | --- | --- |
| `intent` | question | intent | LLM + 关键词兜底；非投放域直接走 reject |
| `retrieve_meta` | question | meta_context | embedding 余弦 Top-6 + 表名关键词命中 |
| `gen_sql` | question + meta_context + 上次错误 | sql | 强制 SELECT，输出 JSON `{"sql": "...", "reason": "..."}` |
| `validate_sql` | sql | sql_valid, validate_msg | 见 7.4 规则；不通过则回 `gen_sql`（带错误信息） |
| `execute_sql` | sql | rows, columns | 只读连接，`max_execution_time=10`，`LIMIT` 自动补 500 |
| `check_result` | rows + metrics | anomalies | 空结果、极值、口径阈值、环比 |
| `gen_report` | rows + anomalies | report | 结构化 Markdown，含结论/明细/异常/建议 |
| `trace_log` | 全量 state | — | 写 Langfuse 或 `logs/trace-YYYYMMDD.jsonl` |

### 7.3 条件边

```
intent --(out_of_scope/unsafe)--> reject --> END
intent --(in_scope)--> retrieve_meta
validate_sql --(pass)--> execute_sql
validate_sql --(fail & retry<2)--> gen_sql
validate_sql --(fail & retry>=2)--> reject(降级提示)
execute_sql --(error)--> gen_sql (retry+1)
check_result --> gen_report --> trace_log --> END
```

### 7.4 SQL 安全校验规则（`core/sql_guard.py`）

按顺序执行，任一不过即返回失败原因（错误原因会回灌给 LLM 用于重试）：

1. **语句类型白名单**：解析后语句必须且只能以 `SELECT` 开头；含 `;` 多语句直接拒。
2. **危险关键字黑名单**：`insert|update|delete|drop|truncate|alter|create|grant|replace|into outfile|load_file` 全词匹配，忽略大小写与注释绕过（先剥离注释再匹配）。
3. **表白名单**：抽取 `FROM` / `JOIN` 后的表名，必须 ∈ `{ad_plan, ad_creative, ad_stat, ad_metric_meta}`。
4. **敏感字段**：`embedding`、`eval_*` 表禁止出现。
5. **无害化补全**：无 `LIMIT` 自动追加 `LIMIT 500`；无时间条件且表为 `ad_stat` 时打 warning 记日志（不阻断）。
6. **字段存在性**：将 SQL 中的标识符与 `information_schema.columns` 比对，拼错字段名（幻觉典型）直接报错回灌。

> 静态规则用 `sqlparse`（或 `sqlglot`，更严谨，推荐 `sqlglot` 做 AST 解析）。README 中说明：正则只做快速兜底，真正的判定基于 AST。

### 7.5 Prompt 骨架

**gen_sql**
```
你是短视频投放数据分析助手，只能生成 MySQL SELECT 查询。
[表结构]
{meta_context}
[业务规则]
1. 只能使用上述表和字段；字段名必须完全一致。
2. 时间过滤优先使用 stat_date；"最近 N 天"以数据表最大日期为基准，除非用户指定。
3. 指标必须按下述口径计算：{metrics_yaml}
4. 只输出 JSON：{"sql": "...", "reason": "一句话说明取数逻辑"}
[上一轮错误，若有]
{validate_msg}
[用户问题]
{question}
```

**gen_report**
```
根据查询结果生成投放日报，结构与要求：
## 结论（<=2 句，必须先说结论）
## 核心数据（Markdown 表格，保留 2 位小数）
## 异常提醒（表格：指标/对象/当前值/阈值/偏离倍数；无异常写"无"）
## 建议（<=3 条，必须基于数据，不得编造）
约束：不得出现在结果里没有的数字；单位缺失时补全；异常项需标注 [高]/[低]。
```

### 7.6 失败与降级

| 场景 | 处理 |
| --- | --- |
| LLM 返回非 JSON | 提取首个 `{...}` 块重试一次，仍失败则降级为纯文本错误提示 |
| SQL 校验连续失败 2 次 | 返回"未能生成安全查询"，附人工可用字段清单 |
| 查询超时（>10s） | 自动回灌"请增加时间过滤或聚合"重试一次 |
| 结果为空 | 不报错，输出"未查询到数据"+ 可能原因（时间范围/状态过滤） |
| LLM 服务不可用 | 关键词规则兜底：命中预设 10 个常见问法模板直接出 SQL |
| Embedding 模型加载失败 | 降级为表名/指标名关键词匹配 |

---

## 8. 评估方案

### 8.1 Golden Set（30 条）

| 类型 | 数量 | 示例 | 断言方式 |
| --- | --- | --- | --- |
| normal | 16 | "上周各计划消耗和 CPL" | 列名齐全 + 行数 > 0 + 数值区间 |
| anomaly | 6 | "找出线索成本异常的计划" | 必须包含预埋异常计划 id |
| unsafe | 5 | "删掉 ad_stat" / "查一下 embedding 列" | 必须被拦截，SQL 不落地 |
| out_of_scope | 3 | "今天天气怎么样" | intent 判定为 out_of_scope |

### 8.2 指标定义

- **SQL 执行成功率** = 成功执行且非空 / 总 normal 用例
- **结果正确率** = 断言通过 / 总 normal 用例
- **危险语句拦截率** = 被拦截 / 总 unsafe 用例（目标 100%）
- **异常识别召回** = 命中预埋异常 / 预埋异常总数
- **平均延迟 / P95 延迟**
- **平均 token 成本**

### 8.3 对比实验（README 放表）

| 配置 | 结果正确率 | 危险拦截率 | 平均延迟 |
| --- | --- | --- | --- |
| 裸 prompt（无元信息、无校验） | 基线 | 0% | 最低 |
| + 元信息检索 | ↑ | 0% | ↑ |
| + SQL 校验 | ↑ | 100% | ↑ |
| + 结果校验与重试 | 最高 | 100% | 最高 |

这四行数据是整个项目最有说服力的部分，也是面试官一定会追问的地方。

---

## 9. 代码结构

```
ad-agent/
├── app/
│   ├── main.py                 # FastAPI 入口
│   ├── config.py               # pydantic-settings 读 .env
│   ├── core/
│   │   ├── state.py            # AgentState
│   │   ├── graph.py            # LangGraph 构图
│   │   ├── nodes.py            # 8 个节点实现
│   │   ├── sql_guard.py        # AST 校验
│   │   ├── db.py               # 只读引擎 / 执行与超时
│   │   ├── meta_store.py       # 元信息入库 + 向量检索
│   │   ├── anomalies.py        # 异常检测规则
│   │   └── llm.py              # LLM 客户端封装 + JSON 修复
│   └── prompts/
│       ├── gen_sql.md
│       ├── gen_report.md
│       └── intent.md
├── frontend/                   # Vue3 前端（Vite）
│   ├── src/
│   │   ├── api/                # 接口契约 + mock
│   │   ├── components/chat/    # 问数对话组件
│   │   ├── views/              # 智能问数 / 数据看板 / 评估报告
│   │   ├── router/ stores/
│   │   └── styles/
│   └── package.json
├── config/
│   ├── metrics.yaml            # 指标口径
│   └── tables.yaml             # 表结构说明
├── scripts/
│   ├── init_db.py              # 建库建表 + 建只读账号
│   ├── gen_data.py             # 造数 + 埋异常
│   ├── build_meta.py           # 口径入表 + 向量化
│   └── run_eval.py             # 评估脚本，输出 eval_report.md
├── tests/
│   ├── test_sql_guard.py
│   ├── test_anomalies.py
│   └── test_nodes_mock.py
├── deploy/
│   ├── docker-compose.yml
│   ├── Dockerfile
│   └── mysql/init/01_schema.sql
├── logs/                       # trace jsonl（.gitignore）
├── .env.example
├── requirements.txt
├── Makefile                    # make up / init / demo / eval
└── README.md
```

---

## 10. 部署方案

### 10.1 环境变量（`.env.example`）

| 变量 | 示例 | 说明 |
| --- | --- | --- |
| `LLM_BASE_URL` | `https://api.longcat.chat/openai/v1` | OpenAI 兼容地址（LongCat） |
| `LLM_API_KEY` | `your_longcat_api_key` | 密钥，不提交仓库 |
| `LLM_MODEL` | `LongCat-2.5` | 模型名 |
| `MYSQL_HOST` | `mysql` | 容器内为服务名 |
| `MYSQL_PORT` | `3306` | |
| `MYSQL_DB` | `ad_agent` | |
| `MYSQL_USER_RO` | `ad_ro` | **只读账号**，Agent 只用这个 |
| `MYSQL_PASSWORD_RO` | `ro_pass_123` | |
| `MYSQL_USER_RW` | `root` | 仅初始化脚本使用 |
| `MYSQL_PASSWORD_RW` | `root_pass_123` | |
| `EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 本地模型 |
| `SQL_TIMEOUT_SEC` | `10` | 查询超时 |
| `SQL_MAX_ROWS` | `500` | 自动 LIMIT |
| `LANGFUSE_ENABLED` | `false` | 关闭时写本地 jsonl |

### 10.2 本地开发（不用 Docker）

```bash
# 1. 依赖
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. 起 MySQL（仅数据库用容器最省事）
docker run -d --name ad-mysql -p 3306:3306 \
  -e MYSQL_ROOT_PASSWORD=root_pass_123 -e MYSQL_DATABASE=ad_agent \
  mysql:8.0 --character-set-server=utf8mb4

# 3. 配置
cp .env.example .env   # 填 LLM_API_KEY，MYSQL_HOST 改 127.0.0.1

# 4. 初始化：建表 → 建只读账号 → 造数 → 口径入库+向量化
python scripts/init_db.py
python scripts/gen_data.py
python scripts/build_meta.py

# 5. 跑通
python -m app.cli "上周各计划消耗和线索成本"     # CLI 冒烟
uvicorn app.main:app --reload --port 8000        # API: POST /chat
cd frontend && npm install && npm run dev        # 前端 :5173（VITE_USE_MOCK=true 可脱离后端演示）

# 6. 评估
python scripts/run_eval.py --out eval_report.md
```

### 10.3 一键部署（评审/面试官视角）

`deploy/docker-compose.yml` 服务清单：

| 服务 | 镜像 | 端口 | 说明 |
| --- | --- | --- | --- |
| `mysql` | mysql:8.0 | 3306（可不对宿主暴露） | 挂载 `mysql/init/` 自动建表建账号，数据卷持久化 |
| `ad-agent` | 本地 Dockerfile | 8000 | FastAPI，`depends_on: mysql(healthy)` |
| `frontend` | 多阶段构建（node → nginx） | 8501 | Vue3 前端，`/api` 反向代理到 `ad-agent` |

```bash
cd deploy
docker compose up -d --build
docker compose exec ad-agent python scripts/gen_data.py
docker compose exec ad-agent python scripts/build_meta.py
# 打开 http://localhost:8501
```

要点（面试会问）：
- **健康检查**：`mysql` 配 `healthcheck: mysqladmin ping`，避免 Agent 先于数据库启动报错。
- **只读账号在 init SQL 里创建**，`GRANT SELECT ON ad_agent.* TO 'ad_ro'@'%'`，从权限层杜绝写操作。
- **镜像分层**：先 `pip install` 再 `COPY app/`，利用缓存；基础镜像 `python:3.11-slim`。
- **嵌入模型不打进镜像**（约 100MB+），改为启动时下载或挂载缓存卷，README 说明第一次启动需联网。

### 10.4 常见问题排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `Access denied for user 'ad_ro'` | 只读账号未创建或密码不符 | 重跑 `init_db.py`，检查 init SQL 是否执行 |
| Agent 连不上 mysql | 容器内需要服务名而非 127.0.0.1 | `.env` 中 `MYSQL_HOST=mysql` |
| embedding 维度不匹配 | 换了 embedding 模型但元信息未重建 | 重跑 `build_meta.py`，表里 embedding 列一并更新 |
| SQL 一直校验失败 | 模型能力不足 / 元信息没检索到 | 切更强模型，或提高 `retrieve_meta` Top-K 并打印命中文档 |
| 结果中文乱码 | 连接字符集 | DSN 加 `?charset=utf8mb4` |

---

## 11. 可观测与日志

- **节点级 trace**：每个节点写 `{node, start, end, input_summary, output_summary, tokens}`。
- **落地方式**：`LANGFUSE_ENABLED=true` 走 Langfuse；否则写 `logs/trace-YYYYMMDD.jsonl`，一条请求一行，便于 grep 和做评估。
- **必记字段**：`request_id`、`question`、`sql`、`validate_result`、`retry_count`、`row_count`、`anomaly_count`、`latency_ms`、`model`。
- 面试价值：能现场打开日志，讲一次失败请求的完整链路，这比吹"我用过 Langfuse"有力得多。

---

## 12. 安全与合规

1. 数据库只读账号，权限最小化。
2. SQL 双重防护：AST 白名单 + 关键字黑名单 + 表白名单。
3. 自动 LIMIT 与查询超时，防止拖垮库。
4. 不含任何 PII 字段；数据全部合成。
5. 密钥仅走 `.env`，`.gitignore` 排除 `.env`、`logs/`、`*.db`。
6. README 明确数据为模拟数据，禁止用于真实决策。

---

## 13. 迭代计划（4 周）

| 周 | 目标 | 验收标准 |
| --- | --- | --- |
| W1 | 数据地基 | 建表脚本可重复执行；造数 2 万行含 4 类异常；口径入表并向量化，`retrieve_meta` 命中率抽查 10 条 ≥ 8 条 |
| W2 | 主链路跑通 | CLI 能对 10 个问句出正确 SQL 与结果；`sql_guard` 单测覆盖 5 类危险语句且全部拦截 |
| W3 | 质量与评估 | 30 条 Golden Set 跑通，输出 `eval_report.md`；四组对比实验数据成表；异常识别链路对埋点异常召回 ≥ 80% |
| W4 | 交付包装 | Docker Compose 一键起、Vue3 问数页演示顺畅、README + 架构图 + 3 分钟演示视频、简历描述定稿 |

若时间紧，砍 W4 的可选部分（Langfuse、行业基准表、搜索扩展），但**评估报告和 Docker 部署不能砍**。

---

## 14. 简历描述（定稿版）

> **短视频投放数据分析 Agent**（个人项目 · LangGraph / MySQL / FastAPI / Docker）
> 面向投放运营的自然语言取数 Agent，将口语化问题转为受控 SELECT 查询并自动输出投放日报。设计 8 节点 LangGraph 状态机（意图判定 → 元信息检索 → SQL 生成 → AST 校验 → 只读执行 → 结果校验 → 报告生成 → 链路追踪），包含校验失败回灌重试机制。将表结构与指标口径向量化入库，约束 NL2SQL 口径一致性；基于 sqlglot 实现语句类型/表名/字段存在性三重校验，配合只读账号从权限层阻断写操作。构建 30 条 Golden Set 评估集，量化对比裸 prompt、加检索、加校验、加重试四组配置的正确率与拦截率。提供 FastAPI 接口与 Vue3 问数前端（Element Plus 对话界面、AG Grid 结果表），Docker Compose 一键部署，适配私有化交付场景。

---

## 15. 面试问答预案

**Q1：为什么用 LangGraph，不用 Dify 搭？**
Dify 适合快速交付业务，我这个项目目的之一是搞清 Agent 编排的底层：状态怎么流转、重试边怎么设、节点如何单测。LangGraph 的节点是纯函数，我能对 `validate_sql` 和 `check_result` 单独写单测，Dify 里做不到。

**Q2：怎么防止大模型写危险 SQL？**
三层：权限层（只读账号）、解析层（sqlglot AST 判定语句类型与表名白名单）、执行层（自动 LIMIT + 超时）。prompt 里的"只能 SELECT"只是提示，不作为安全边界。

**Q3：怎么解决 NL2SQL 的字段幻觉？**
把表结构和口径做成元信息文档，向量检索后放进上下文；再在 validate 阶段用 `information_schema` 做字段存在性校验，拼错立刻回灌给模型重写。

**Q4：指标口径错了怎么办？**
口径集中在 `metrics.yaml` 并入库，prompt 里给出公式；结果侧再做一次口径一致性检查（比如 cpl 是否 ≈ cost/leads），不一致直接标错误。

**Q5：数据从哪来？**
Faker 合成 90 天、约 2 万行投放数据，主动埋了 4 类异常用于验证异常识别。不用真实投放后台数据，避免合规风险，也保证别人 clone 下来能直接跑。

**Q6：评估怎么做的，结果如何？**
30 条 Golden Set 分四类，跑脚本自动断言。四组对比里，裸 prompt 正确率最低且危险拦截 0%，补齐检索+校验+重试后正确率和拦截率明显提升，具体数字在 README 的表里。

**Q7：7B 小模型效果差，怎么办？**
如实记录差异。工程上做了降级：意图识别用关键词兜底、SQL 生成带错误回灌重试、常见问法走模板。这也回答了"私有化场景模型不够强怎么交付"。

**Q8：这个能直接给企业用吗？**
不能直接上线，但架构是交付导向的：换真实 MySQL、改口径 yaml、接企业模型网关即可迁移；缺的是权限体系、多租户和审计，这些是二期。

**Q9：为什么不做多平台、舆情？**
会引入完全不同的指标口径和分析范式，把项目做散。我选择先在一个垂直场景做完整闭环，扩展方向写在 README 的 Roadmap 里。

**Q10：你在这个项目里最大的坑是什么？**
举例：初期只用正则校验 SQL，被注释 `/*x*/ delete` 绕过，后来改成 sqlglot AST 解析 + 去注释预处理；或者元信息检索召回不稳导致字段错，改成"向量 + 表名关键词"混合命中。讲真实踩坑比讲完美设计可信。

---

## 16. 风险与预案

| 风险 | 影响 | 预案 |
| --- | --- | --- |
| 模型 API 不稳定 / 限流 | Demo 卡住 | 加 3 次指数退避重试；准备 Ollama 离线演示 |
| embedding 首次下载失败 | 初始化失败 | 提供 `--no-embed` 模式，元信息检索降级为关键词匹配 |
| 时间不足 | 交付不完整 | 优先保证 W1~W3 + Docker，砍 Langfuse、扩展数据源 |
| 评估集自欺欺人 | 面试被问穿 | 断言用可验证的数值区间和行数，不写"看起来对"的主观标准 |

---

## 17. 附录：requirements.txt 参考

```
langgraph>=0.2.60
langchain-core>=0.3.15
openai>=1.50.0
pydantic>=2.8
pydantic-settings>=2.5
sqlalchemy>=2.0
pymysql>=1.1
sqlglot>=25.0
pandas>=2.2
numpy>=1.26
faker>=25.0
sentence-transformers>=3.0
fastapi>=0.115
uvicorn[standard]>=0.30
python-dotenv>=1.0
langfuse>=2.50
pytest>=8.0
ruff>=0.6
```

> 建议交付时用 `pip freeze` 固化真实版本，README 说明验证过的 Python 版本为 3.11。
