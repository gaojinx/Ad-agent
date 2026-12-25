# MCP 网关与语义层（数据面架构）

> 目标架构：AI 会话不再直连数仓写 SQL，而是经过一条受管控的数据面。
> 本文对应实现：`app/gateway`（网关）、`app/mcp`（瘦工具 MCP Server）、`app/semantic`（语义层）、`config/semantic/*.yaml`（声明式定义）。

## 一、分层总览

```text
AI 会话（每个会话/角色只看到被允许的工具）
   │  ① 外部 AI 工具（Claude Code 等）：stdio 或 /mcp/report/mcp（HTTP + 网关 Key）
   │  ② 站内 Agent / IM 机器人：进程内 facade（角色由服务端写死，AI 无法自报）
   ▼
MCP 网关（app/gateway）
   鉴权（Key→角色）· 限流（每会话/分钟）· 审计日志（logs/mcp_audit-*.jsonl）
   · 工具白名单（按角色）· 版本管理（语义层版本锁定）
   ▼
MCP Server 工具（app/mcp，共 11 个：语义报表 4 + 数据库数据域 7）
   ├─ 语义报表：list_reports_tool() / get_report_schema_tool(report) / query_report_tool(...) / get_semantic_version_tool()
   ├─ 数据目录与结构：list_data_sources_tool() / get_data_schema_tool(data_type, table_name)
   ├─ 按数据域查询：query_ad_stat_tool(...) / query_ad_plan_tool(...) / query_ad_creative_tool(...) / query_imported_data_tool(...)
   └─ 指标口径：get_metric_definitions_tool(...)
   ▼
语义层（app/semantic + config/semantic/*.yaml）与数据域工具实现（app/mcp/data_tools.py）
   指标/维度/报表/权限规则：声明式定义、带版本号；
   编译器/工具把参数编译成参数化 SQL（标识符白名单 + 值全绑定 + 强制 LIMIT）
   ▼
数仓（app/core/db 只读引擎）
   只读副本（MYSQL_RO_HOST）+ 最小权限服务账号（ad_ro，仅 SELECT）；
   root/特权账号在连接建立前被硬守卫拒绝，绝不用 root 查数仓
```

## 二、目录结构

| 路径 | 职责 |
| --- | --- |
| `config/semantic/manifest.yaml` | 语义层清单：版本号、指标口径、维度、角色行级权限 |
| `config/semantic/reports.yaml` | 报表目录：每张报表的 FROM 骨架、可用维度/指标、角色可见性 |
| `app/semantic/models.py` | Pydantic 声明模型（MetricDef / DimensionDef / ReportDef / RowFilter / QueryRequest） |
| `app/semantic/loader.py` | YAML 加载 + 交叉引用校验（mtime 缓存，改文件即时生效） |
| `app/semantic/compiler.py` | QueryRequest → 参数化 SQL；白名单校验、行级权限注入、LIMIT 收紧 |
| `app/semantic/executor.py` | 只读执行（执行前 root 守卫） |
| `app/mcp/report_tools.py` | 语义报表工具纯函数实现（网关 facade 与 MCP 协议共用同一份） |
| `app/mcp/data_tools.py` | 数据库数据域工具纯函数实现（投放事实/计划/创意/导入表/指标口径） |
| `app/mcp/report_server.py` | MCP 协议封装：`GovernedServer` 在协议层执行白名单/限流/审计 |
| `app/gateway/policy.py` | 角色→工具白名单；语义层版本管理 |
| `app/gateway/keys.py` | 网关 Key 管理（创建/启停/删除，runtime_settings.json 持久化） |
| `app/gateway/audit.py` | JSONL 审计（数仓不可用时也可靠落盘） |
| `app/gateway/facade.py` | 进程内统一调用入口（站内 Agent 用，与 HTTP 同一策略链） |
| `app/gateway/router.py` | HTTP 面：`/mcp/report`（协议端点挂载）+ `/mcp/gateway/*`（管理接口） |
| `app/core/semantic_nodes.py` | Agent 语义通道节点（DATA_CHANNEL=semantic 时替换 NL2SQL 节点） |
| `app/core/mcp_data_nodes.py` | Agent 数据 MCP 通道节点（DATA_CHANNEL=mcp 默认，按数据域调用数据工具） |
| `app/core/api_auth.py` | HTTP 鉴权依赖（从 main.py 下沉，主应用与网关路由共用） |

## 三、角色与工具白名单

| 角色 | 可见工具 | 行级权限 |
| --- | --- | --- |
| `analyst` | 全部 11 个（语义报表 4 + 数据库 7） | 按报表 roles 与 role_filters |
| `agent`（站内 Agent 固定角色） | 全部 11 个 | 同上 |
| `viewer` | list_reports_tool / get_report_schema_tool / get_semantic_version_tool / list_data_sources_tool / get_data_schema_tool / get_metric_definitions_tool | 不能取数 |
| `admin` | 全部 11 个（Key 管理另走设置令牌） | 同 analyst |

- 白名单在**两层**生效：`tools/list` 按角色收敛（viewer 根本看不到 query_report_tool）；`tools/call` 再校验一次，直呼被拒（`网关拒绝` 错误结果）。
- 行级权限在**编译期**强制注入 WHERE（`role_filters`），且请求方不允许对受控维度再过滤（视为越权尝试直接拒绝）。
- **限流范围**：只对网关 Key 会话按「每会话每分钟」计数（`MCP_GATEWAY_RATE_PER_MIN`，0 关闭）；进程内受信调用（站内 Agent / 业务直查）不占网关配额——站内有 `agent_max_concurrency` 并发闸与全局 IP 级写限流兜底，且语义通道一题要消耗多次工具调用，共享配额会把全站问答压到个位数题/分钟。审计对全部会话生效。
- **Key 存储**：runtime_settings.json 只存 SHA-256 哈希 + 前 8 位前缀，配置文件被读取/备份/误提交不泄露可用凭据；完整 Key 仅创建响应返回一次。

### 3.1 数据库 MCP 工具（按数据域拆分）

除语义报表工具外，数据库表本身也以 MCP 工具暴露（实现 `app/mcp/data_tools.py`，默认取数通道 `DATA_CHANNEL=mcp` 使用）：

| 工具 | 数据域 | 说明 |
| --- | --- | --- |
| `list_data_sources_tool` | 目录 | 列出投放事实、计划、创意、导出表（imp_*）与指标口径 |
| `get_data_schema_tool` | 元数据 | 查看某类数据的字段/维度/指标；`imported` 需传 `table_name` |
| `query_ad_stat_tool` | 投放事实 | 指标聚合 + 维度分组 + 过滤 + 日期范围，支持 `dry_run` |
| `query_ad_plan_tool` | 计划维表 | 计划名称、渠道、预算、状态、投放周期 |
| `query_ad_creative_tool` | 创意维表 | 创意标题、类型、时长及所属计划/渠道 |
| `query_imported_data_tool` | 导入数据 | 查询 imported_table 登记的 imp_* 表，支持分组聚合与日期过滤 |
| `get_metric_definitions_tool` | 指标口径 | 指标显示名、定义、公式、单位、阈值、别名 |

- 所有字段/表名来自语义层与导入登记元数据白名单，过滤值全部参数绑定，只走只读引擎（root 硬禁用）；
- 每个工具调用都经过 MCP 网关 facade 的白名单、版本、审计链，外部 HTTP/stdio 与站内 Agent 共用同一实现。

## 四、语义层版本管理

1. `config/semantic/manifest.yaml` 顶部 `version`（整数递增）+ `updated`；
2. `get_semantic_version_tool` 工具随时可查；审计日志记录每次调用命中的版本；
3. 调用方可锁定版本：进程内 facade `call_tool(..., required_version=N)`；版本漂移立即拒绝（`PolicyError`），提示对齐后重试；
4. 加载即校验交叉引用（报表引用的指标/维度必须存在），坏定义在启动时立刻报错。

## 五、接入方式

### 5.1 外部 AI 工具（Claude Code 等）

**stdio（本地，最简单）**——默认角色 analyst：

```json
{
  "mcpServers": {
    "ad-reports": {
      "command": "D:/AllProject/MY/Ad-agent/.venv/Scripts/python.exe",
      "args": ["-m", "app.mcp.report_server"],
      "cwd": "D:/AllProject/MY/Ad-agent"
    }
  }
}
```

**HTTP（远程，走网关全策略链）**：

1. 创建 Key（管理员）：`POST /mcp/gateway/keys`，body `{"name": "claude-code", "role": "analyst"}`，响应里拿一次完整 Key；
2. 接入端点 `http://<host>:8000/mcp/report/mcp`，请求头 `Authorization: Bearer <Key>`（或 `X-MCP-Key`）；
3. 网关按 Key 解析角色：`tools/list` 只返回该角色可见的工具。

### 5.2 站内 Agent（DATA_CHANNEL=mcp 默认 / semantic 可选）

**默认 `DATA_CHANNEL=mcp`**（改 `.env` 后需重启，graph 按 `lru_cache` 编译）：`retrieve_meta / gen_sql / validate_sql / execute_sql` 换成数据 MCP 通道实现（`app/core/mcp_data_nodes.py`），节点名与 state 键不变、路由函数零改动：

- 检索：`list_data_sources_tool` + `get_data_schema_tool` 生成数据目录上下文（投放事实/计划/创意/导入表/指标口径）；
- 生成：LLM 选择数据域工具与参数（提示词 `app/prompts/gen_mcp_query.md`）：投放效果→`query_ad_stat_tool`、计划信息→`query_ad_plan_tool`、创意信息→`query_ad_creative_tool`、导入表→`query_imported_data_tool`；无 LLM 时按关键词模板兜底，滚动时间窗自动对齐数据覆盖范围；
- 校验：经网关 `dry_run` 校验参数并生成 SQL 预览，拒绝文案回灌重试；
- 执行：经网关调用对应数据工具，产出与 NL2SQL 链兼容的 rows/columns/sql_tables。

**可选 `DATA_CHANNEL=semantic`**：LangGraph 取数节点换成语义通道实现（`app/core/semantic_nodes.py`）：

- 检索：`list_reports_tool` + `get_report_schema_tool` 生成报表目录上下文（按语义层版本缓存，改声明文件自动失效）；
- 生成：LLM 产出 **query_report_tool 查询规格**（报表+指标+维度+过滤），不再写 SQL（提示词 `app/prompts/gen_query.md`）；
- 校验：`dry_run` 编译校验；执行：经网关真实执行，产出兼容 rows/columns/sql_tables。

**边界**：数据 MCP 通道覆盖核心表与导入表的结构化查询；客户 ID 拆账号、多时段 UNION 等复杂 SQL 场景仍可切回 `DATA_CHANNEL=nl2sql`。切换默认通道前建议先跑全量评估（`scripts/run_eval.py`）确认 Golden Set 通过率。

**运维热切**：`MCP_GATEWAY_ENABLED` / `MCP_GATEWAY_RATE_PER_MIN` / `MCP_GATEWAY_ALLOWED_HOSTS` / `mcp_disabled_tools` 支持设置页/`PUT /settings`（内置工具启停走 `PUT /mcp/gateway/tools`）运行时修改（立即生效）；`DATA_CHANNEL` 需改 `.env` 后重启。

### 5.3 业务代码 / 前端直查

`POST /mcp/gateway/query`（业务令牌）：走 facade 同一条策略链，角色固定 `agent`；`GET /mcp/gateway/catalog` 返回站内会话可见（已启用）工具目录。

内置工具管理：`GET /mcp/gateway/tools` 返回完整工具目录，每项含 `name/description/category/category_label/enabled`；`PUT /mcp/gateway/tools` 提交 `{"disabled_tools":[...]}`（未知工具返回 422），写入 `runtime_settings.json` 后热生效。被停用的工具会从 `tools/list`、`/mcp/gateway/catalog`、角色白名单及站内 Agent 上下文/提示词候选里移除，直接调用会被策略拒绝。

## 六、HTTP 接口一览

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| ANY | `/mcp/report/mcp` | 网关 Key | MCP streamable-http 协议端点（无状态 JSON 模式） |
| GET | `/mcp/gateway/health` | 无 | 网关启停状态 |
| GET | `/mcp/gateway/info` | 设置令牌 | 角色/白名单/语义层版本/Key 摘要 |
| GET/POST | `/mcp/gateway/keys` | 设置令牌 | Key 列表（打码，含过期状态）/ 创建（完整 Key 只返回一次；`expires_days` 可选有效期，到期自动失效） |
| PATCH/DELETE | `/mcp/gateway/keys/{name}` | 设置令牌 | 启停 / 删除 |
| GET | `/mcp/gateway/audit` | 设置令牌 | 最近审计记录（默认 50 条） |
| GET | `/mcp/gateway/catalog` | 业务令牌 | 站内会话工具目录（仅已启用） |
| GET | `/mcp/gateway/tools` | 设置令牌（超级管理员） | 全部内置工具目录（含分类与启用状态） |
| PUT | `/mcp/gateway/tools` | 设置令牌（超级管理员） | 保存内置工具启停清单（`disabled_tools`），热生效 |
| POST | `/mcp/gateway/query` | 业务令牌 | 进程内直查（facade 链路） |

## 七、新增一张报表（示例）

```yaml
# config/semantic/reports.yaml
reports:
  plan_budget:
    display_name: 计划预算
    description: 计划维度预算与状态清单
    from_clause: "ad_plan p"
    date_column: p.start_date          # 无日期维度时也可用其它列或不填日期
    dimensions: [channel, plan_id, plan_name]   # 引用 manifest.yaml 里的维度
    metrics: []                                 # 纯维度报表允许无指标（需至少一个维度）
    roles: ["analyst", "agent"]                 # viewer 不可见
```

改完把 `manifest.yaml` 的 `version` +1；`list_reports_tool` / `get_report_schema_tool` 立即反映新定义（mtime 缓存自动失效）。

## 八、安全清单

- AI 不写 SQL：query_report_tool 只能引用语义层声明的报表/维度/指标，数据域工具只接受白名单字段/维度/指标与固定操作符；值全部参数绑定，参数类型/格式非法统一拒绝为可读错误，可进重试循环；
- 标识符零拼接：表/列名全部来自受版本管理的 YAML，请求字符串不进 SQL；
- 行级权限编译期注入，越权过滤直接拒绝；
- Key 哈希落盘：runtime_settings.json 不含可用凭据（SHA-256 + 前缀摘要），查找走常数时间比较；
- root 硬禁用：只读账号为 root/admin/空时，连接建立前抛错（`app/core/db.assert_readonly_user`）；
- 只读副本隔离：`MYSQL_RO_HOST/MYSQL_RO_PORT` 把查询流量从主库剥离；
- 审计独立落盘：`logs/mcp_audit-YYYYMMDD.jsonl`（含耗时/语义层版本/取数行数），不依赖数仓可用性；
- 限流复用全局 RateLimiter（支持 Redis 跨进程）：网关按 Key 会话计数；站内进程外请求另有全局 IP 级写限流（`/mcp/` 前缀已在 `_RATE_LIMIT_PREFIXES` 内）；
- 口径防漂移：CI 测试断言 `config/metrics.yaml`（NL2SQL 通道）与 `config/semantic/manifest.yaml`（语义层）的阈值/方向一致，两通道对同一问题不会给出不同异常判断。
