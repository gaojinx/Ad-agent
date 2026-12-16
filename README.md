# 短视频投放数据分析 Agent

用自然语言查询投放数据：**意图判定 → 元信息检索 → NL2SQL → SQL 安全校验 → 执行 → 结果校验/异常检测 → 日报生成**，全链路可追踪。

- 后端：FastAPI + LangGraph + MySQL 8
- 模型：任意 OpenAI 兼容接口（默认 LongCat-2.5）
- 安全：只读账号 + sqlglot AST 校验 + 表白名单 + 自动 LIMIT
- 评估：32 条 Golden Set，覆盖取数、异常、危险语句、域外问题

## 能力边界

支持：

- 按计划 / 渠道 / 创意查看消耗、曝光、点击、线索、转化、成交
- CPL / CTR / CVR / CPM / ROI 计算与阈值告警
- 昨日 / 上周 / 本月 / 最近 N 天等时间范围
- 有消耗无线索、CPL 超标、CTR 过低、ROI 过低等异常识别
- 自动回查上一个等长周期，输出消耗/线索/成本等环比变化
- 结构化日报 + 可执行建议
- 多轮追问（如“那快手呢”），支持一键开启新对话
- 多模型配置与切换（统一在设置页维护，主页面不展示模型信息）
- 定时任务：按天/工作日/每周自动生成投放日报，可立即执行并查看上次报告；失败自动重试 3 次，执行历史落盘，可推送飞书/通用 webhook，多副本部署只允许一个实例调度。支持在对话里“脚本化”任务：AI 根据任务和最近 SQL 直接生成 Python `run(ctx)` 脚本，人工确认后切换脚本通道；脚本执行失败自动回退智能模式
- 上传 CSV/Excel/PDF/Word/图片，解析后参与问答
- 技能库：内置异常诊断 / 渠道对比 / 日报模板，成功问答可自动沉淀新技能，页面支持启停、删除与恢复
- 页面化操作：数据看板、评估报告、定时任务、技能与回收站，以及模型 / 数据源 / 外观 / 数据管理设置
- SSE 流式返回节点进度

不支持：归因分析、自动调价/改预算、跨库查询、写操作。

## 架构

```text
用户问题
   │
   ▼
[intent] 意图判定（LLM + 关键词兜底）
   │ in_scope
   ▼
[retrieve_meta] 指标口径 / 表结构检索（向量 + 关键词降级）
   ▼
[gen_sql] NL2SQL（注入时间范围、字段口径、校验反馈）
   ▼
[validate_sql] sqlglot AST 校验：单语句、只读、表白名单、字段归属、自动 LIMIT
   │ 失败且未超重试次数 → gen_sql
   ▼
[execute_sql] 只读账号执行，超时与行数上限保护
   │ 执行失败且未超重试次数 → gen_sql
   ▼
[check_result] 阈值异常 + 口径一致性 + 环比校验
   ▼
[gen_report] 模板汇总数据 + LLM 生成结论/建议
   ▼
[trace_log] JSONL 追踪，可选上报 Langfuse，返回结构化响应
```

## 技能库

一个技能就是一份 `app/skills/library/<name>/SKILL.md`：front matter 声明 `name / title / keywords / priority / auto`，正文写这类问题该怎么取数、怎么组织结论。技能**不执行 SQL**，只在 `gen_sql` 阶段把指引注入提示词，最终仍要经过 SQL 校验和只读账号，安全边界不变。

- **路由**：按问句命中关键词计分，词越长权重越高；`计划 / 渠道 / 消耗 / 线索` 这类维度通用词单独命中不计分，避免普通聚合问题误命中技能；同分时 `priority` 高者优先。
- **内置技能**：异常诊断、渠道对比、日报/周期汇报。
- **自动学习**：一次问答成功（LLM 可用、SQL 有效且有结果、未命中已有技能）后，后台线程让 LLM 判断是否值得沉淀；限频 300 秒、上限 20 个、按名称与关键词去重，生成 `auto: true` 的技能。学习失败不影响本次回答。
- **管理**：`/skills` 页面可查看指引、启用/停用、删除；删除进回收站保留 30 天，可恢复或彻底删除。修改 SKILL.md 后点“重新加载”或调用 `POST /skills/reload`，无需重启。
- **开关**：`SKILL_AUTOLEARN=0` 关闭自动学习，`SKILL_LOAD_AUTO=0` 不加载自动生成的技能。评估脚本目前只关闭自动学习（`EVAL_MODE`），不会自动排除已沉淀的 `auto` 技能；需要固定基线时显式设置 `SKILL_LOAD_AUTO=0`。

自动学习会写入 `app/skills/library`，要求运行环境可写；多 worker 或多副本部署建议关闭自动学习，或把技能目录换成共享存储。

## 快速开始

### 1. 环境

- Python 3.11+（3.11~3.13 随 requirements 可选安装 sentence-transformers；3.14+ 默认内置哈希向量，3.15+ 也可手动 `pip install sentence-transformers` 启用本地 BGE 真向量——PyPI 已有 cp315 轮子。CI 为控制时长默认走哈希降级，部署要真向量可装依赖或配 `EMBEDDING_API_*` 远端）
- MySQL 8.0+

```bash
pip install -r requirements.txt
cp .env.example .env
```

### 2. 初始化数据

```bash
python scripts/init_db.py       # 建库建表 + 只读账号 + 索引
python scripts/gen_data.py      # 生成约 1.9 万行投放数据
python scripts/build_meta.py    # 口径与表结构入库（无 GPU 可加 --no-embed）
```

### 3. 配置模型

编辑 `.env`：

```dotenv
LLM_BASE_URL=https://api.longcat.chat/openai/v1
LLM_API_KEY=your_key
LLM_MODEL=LongCat-2.5
```

也支持 DeepSeek 等 OpenAI 兼容服务：

```dotenv
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
```

**思考模型开关**：LongCat 系模型 API 默认开启思考，且 reasoning token 计入 `max_tokens`（延迟高、JSON 易被截断）。代码已内置默认：LongCat 系未显式配置时自动 `thinking: disabled`，其他网关不传该参数。优先级：单次请求覆盖（输入框「快速 / 深度思考 / 自动」）> 模型档位 `thinking` 字段 > 环境变量 `LLM_THINKING`（`enabled`/`disabled`，留空走上述默认）。输入框底部工具栏的三段胶囊控制本轮回答模式：快速显式关闭思考；深度思考只对最终作答阶段（日报生成、通用回答）开启，意图识别与 SQL 生成仍走快速，开启时 `max_tokens` 自动放大 4 倍；自动模式在作答节点内按「归因类问句、异常条数、环比变化、结果行数、SQL 重试、是否截断」打分，达到阈值才开思考，首轮判快速但回答不完整时会中途升级深度重试。回答卡会展示可折叠的推理摘要与实际耗时（实测同一归因问句 15s → 35s，思考 1300+ tokens），自动模式额外标明「自动 · 深度思考」或「自动判断本轮保持快速」及判断依据。

图片解析使用 OpenAI 兼容视觉接口。`VISION_BASE_URL` / `VISION_API_KEY` 留空时复用 LLM 配置，只需填模型名：

```dotenv
VISION_MODEL=LongCat-2.5
```

如使用独立视觉服务，再补：

```dotenv
VISION_BASE_URL=https://your-vision-provider/v1
VISION_API_KEY=your_key
VISION_MODEL=your-vl-model
```

LongCat-2.5 已实测支持图片输入；未配置模型时图片上传会返回明确的 400 提示。

也可以在「设置」页维护多个模型（Base URL / 模型名 / Key / 超时），任选一个作为当前使用项；主页面不展示模型信息，切换后对新请求生效。

不确定怎么接？直接在对话里问「怎么添加 AI 的 API」「API Key 在哪配置」——Agent 会按当前代码与运行配置给出页面地址、文件路径、字段名和可照做的步骤（模型不可用时也有确定性指引），不会只回一句「去配环境变量」。

元信息检索支持远程 embedding：配置 OpenAI 兼容的 `/embeddings` 接口后，优先级为「远程 API → 本地 sentence-transformers → 内置哈希向量」：

```dotenv
EMBEDDING_API_BASE_URL=https://api.siliconflow.cn/v1
EMBEDDING_API_KEY=your_key
EMBEDDING_API_MODEL=BAAI/bge-m3
```

配置后执行 `python scripts/build_meta.py` 重建入库向量，再重启服务；`/health` 的 `embedding.status` 会显示 `api`。未配置时保持本地/哈希向量，检索仍可用。

未配置 Key 时自动使用 5 类确定性 SQL 模板，覆盖总计/渠道/计划/创意/零线索等 10 种常见问法。

### 4. 启动

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- Swagger：<http://127.0.0.1:8000/docs>
- 健康检查：`GET /health`

### 5. Docker（可选）

```bash
cd deploy
cp .env.example .env   # 必填：API_TOKEN / SETTINGS_TOKEN / MYSQL_PASSWORD_RW / MYSQL_PASSWORD_RO / AUTH_BOOTSTRAP_PASSWORD
docker compose up -d --build
```

- 前端：<http://127.0.0.1:8501>；API 只绑 `127.0.0.1:8000`，对外统一走 nginx 的 `/api`，绕过反代直连后端会被系统防火墙/安全组挡住
- MySQL 8.0 首次启动自动建表；只读账号由 `deploy/mysql/init/02_readonly_user.sh` 用 `.env` 里的 `MYSQL_USER_RO` / `MYSQL_PASSWORD_RO` 创建，不再把密码写死在 SQL 里（改密码只需改 `.env` + 重建数据卷）
- 登录页初始管理员来自 `AUTH_BOOTSTRAP_ADMIN` / `AUTH_BOOTSTRAP_PASSWORD`，口令仍是默认值时 `/health.security.warnings` 会持续告警，首次登录后请立即改密
- 上传上限 12MB：`frontend/nginx.conf` 的 `client_max_body_size` 与后端 `MAX_REQUEST_BYTES` 保持一致，只改一边会导致大文件 413
- 镜像默认**不装** `sentence-transformers`（`WITH_EMBEDDING=0`，向量检索用内置字符 n-gram 哈希降级，镜像小、构建快）；需要真向量时 `docker compose build --build-arg WITH_EMBEDDING=1`，同时把 `EMBEDDING_ENABLED` 设为 `true`
- TLS：前端容器只监听 80，证书在宿主机反代上终止，参考 `deploy/Caddyfile.example`（含 HSTS 与 SSE 不缓冲配置）
- 数据库备份：`docker compose --profile backup up -d backup` 开启，每 `BACKUP_INTERVAL_SEC`（默认 86400）导一次，gzip 存 `backup_data` 卷，保留 `BACKUP_KEEP`（默认 10）份；不开启时可用 `make backup` 手动导
- **只能单实例**：SSE 会话缓存、通知去重、限流计数、鉴权缓存都在进程内存里，加 `--workers` 或起多副本会出现前端丢事件、同一条通知重复外发；要横向扩展需先把这些状态外置到 Redis
- 日志：compose 已给各服务配 `json-file` 轮转（20MB × 5）；`agent_logs` 卷里的 `trace-*.jsonl` 按天累积，需按需清理
- `API_TOKEN` / `SETTINGS_TOKEN` / `MYSQL_*_PASSWORD` / `AUTH_BOOTSTRAP_PASSWORD` 任一项为空，compose 直接拒绝启动，避免裸奔上线
- `agent_config` 卷持久化定时任务、执行历史、运行时设置；`agent_skills` 卷持久化自动生成的技能，容器重建不丢
- `ad-agent` 带 `/health` 健康检查，`frontend` 等后端健康后再启动；各服务均 `restart: unless-stopped`
- 定时任务结果推送配 `TASK_WEBHOOK_URL`，站内通知外发配 `NOTIFY_WEBHOOK_URL`（支持企业微信 / 飞书 / 钉钉群机器人与通用 JSON webhook，也可在设置页「数据管理 → 通知推送」里改）
- 数据滞后阈值：`DATA_MAX_LAG_DAYS`（默认 2 天）
- 接口限流：`RATE_LIMIT_PER_MIN`（默认 30，0 关闭）；CORS 用 `CORS_ORIGINS` 收紧

如需外部视觉/可观测服务，在 `deploy/.env` 或宿主机环境变量中配置 `VISION_*`、`LANGFUSE_*`。

上线与验收清单见 [doc/P0交付与验收.md](doc/P0交付与验收.md)。

## 快速演示（5 分钟）

```bash
# 后端
make install          # pip install
make init             # 建库建表 + 只读账号
make gen              # 生成约 1.9 万行演示数据
make meta             # 指标口径入库
make api              # 启动 FastAPI（端口 8000）

# 前端（另一个终端）
cd frontend && npm install && npm run dev
```

打开 <http://localhost:5173>，问「上周各计划的消耗和线索成本是多少」。

Docker 一键启动（含 MySQL + Prometheus + Grafana + 模拟数据源）：

```bash
cd deploy && docker compose --profile demo up -d --build
# 前端 http://localhost:8501 | Grafana http://localhost:3000 | 模拟巨量 API http://localhost:8021
```

## ETL 去重演示

事实表主键为 `(stat_date, plan_id, creative_id)`。`scripts/etl_demo.py` 模拟原始层重复投递，再按主键保留最新一条幂等写回：

```bash
python scripts/etl_demo.py
# staging 原始行数：40
# 按主键去重后行数：20
# 重复行数：20
# 事实表行数：18960 -> 18960（幂等写回）
```

## API

### POST /chat

```bash
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"最近7天各渠道的消耗和线索成本","session_id":"demo-1"}'
```

返回：`intent`、`sql`、`columns/rows`、`anomalies`、`report`、`trace`、`latency_ms`。

### POST /chat/stream

SSE 返回每个节点的执行事件，最后一条是 `type=done` 的完整响应：

```bash
curl -N -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"question":"上周抖音的消耗和线索成本"}'
```

```text
id: 1
data: {"type":"node","node":"intent","elapsed_ms":820,...}
id: 2
data: {"type":"node","node":"gen_sql","elapsed_ms":6400,"sql":"SELECT ..."}
id: 3
data: {"type":"done","response":{...}}
```

每条事件带递增 `id`。客户端断线后，用同一个 `request_id` 重新 POST，并带上
`Last-Event-ID: <最后收到的序号>`，服务端只补发缺失事件，Agent 不会重跑。
执行跑在后台线程，HTTP 断开不会中断生成。需要停止时调用：

```bash
curl -X POST http://127.0.0.1:8000/chat/stream/<request_id>/cancel \
  -H "Authorization: Bearer <token>"
```

会话保存在进程内，默认保留 15 分钟；多 worker 部署需要改为 Redis/DB 共享存储。

### POST /files/parse

解析前端上传的文件或图片，返回文本/表格预览；再把 `file_id` 传给 `/chat`：

```bash
curl -X POST http://127.0.0.1:8000/files/parse -F "file=@weekly_cost.xlsx"

curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"消耗最高的计划是哪个？","attachment_ids":["f_xxx"]}'
```

- 支持 CSV/TSV/Excel、TXT/MD/JSON、PDF、DOCX、PNG/JPG/WEBP/GIF/BMP
- 表格返回前 50 行预览 + 完整行数；单文件上限 10MB
- 解析结果内存缓存 30 分钟
- 携带附件时进入文件问答模式，不执行 SQL
- 图片依赖 `VISION_*` 配置

### 其他

| 接口 | 说明 |
| --- | --- |
| `POST /report` | 只返回日报文本 |
| `POST /export` | 导出当前表格：`format` 取 `csv` / `xlsx` / `docx` / `pdf`，可带报告正文 |
| `POST /data/import` | **导入真实数据**：Excel/CSV 建表（`imp_` 前缀）并即刻可问数（需 `SETTINGS_TOKEN`） |
| `GET /data/tables` / `DELETE /data/tables/{name}` | 已导入表列表 / 删除（仅 `imp_` 前缀） |
| `GET /usage/summary` | LLM 用量：近 N 天按天 tokens 与请求数 |
| `GET /sessions/search?q=` | 跨会话搜索历史问答 |
| `GET /health` | 数据库、LLM、视觉模型、embedding 状态 |
| `GET /metrics` | 指标口径与表结构 |
| `GET /dashboard/summary` | 数据看板聚合（KPI、趋势、渠道、计划、异常） |
| `GET /eval/summary` | 评估报告与最新 `eval_run` 记录 |
| `GET /skills` | 技能列表（标题、关键词、优先级、启停状态、指引正文） |
| `PUT /skills/{name}` | 启用 / 停用技能（需 `SETTINGS_TOKEN`） |
| `DELETE /skills/{name}` | 删除技能并移入回收站，保留 30 天 |
| `POST /skills/reload` | 重新扫描 `app/skills/library`，无需重启 |
| `GET /skills/trash`、`POST /skills/trash/{name}/restore` | 技能回收站列表 / 恢复 |
| `DELETE /skills/trash/{name}`、`DELETE /skills/trash` | 彻底删除单个 / 清空回收站 |
| `GET/PUT /settings` | 运行时配置（需 `SETTINGS_TOKEN`） |
| `POST /settings/test`、`POST /settings/test-db` | 测试模型 / 数据库连通性（需 `SETTINGS_TOKEN`） |
| `GET/POST /tasks` | 定时任务列表 / 创建（需 `SETTINGS_TOKEN`） |
| `PUT/DELETE /tasks/{id}` | 更新 / 删除定时任务（删除进回收站保留 30 天） |
| `GET /tasks/trash`、`POST /tasks/trash/{id}/restore` | 任务回收站 / 恢复任务 |
| `DELETE /tasks/trash/{id}`、`DELETE /tasks/trash` | 彻底删除 / 清空任务回收站 |
| `POST /tasks/{id}/run` | 立即执行任务并返回最新报告 |
| `POST /tasks/{id}/script` | AI 生成 Python `run(ctx)` 脚本草稿并实跑校验（不自动启用） |
| `PUT /tasks/{id}/mode` | 人工确认后切换 `smart` / `script` 执行通道 |
| `GET /tasks/{id}/runs` | 任务执行历史（状态、重试次数、耗时、错误，需 `SETTINGS_TOKEN`） |
| `GET /docs` | OpenAPI 文档 |

`API_TOKEN` 非空时，`/chat`、`/chat/stream`、`/report` 需要携带 `Authorization: Bearer <token>`。
前端可在浏览器 `localStorage` 写入 `ad-agent:api-token`，请求会自动带上该请求头（设置页暂不暴露输入框）。
`RATE_LIMIT_PER_MIN` 对 `/chat`、`/chat/stream`、`/files/parse`、`/report` 按客户端 IP 限流（优先取 `X-Real-IP`/`X-Forwarded-For`），超限返回 429 与 `Retry-After`。

导出统一走后端 `/export`：结果表格可选 Excel / CSV / Word / PDF。Excel 含“投放数据 + 分析结论”两个 sheet；Word/PDF 带问题、统计区间、结论与明细表；CSV 保持纯表格便于二次处理；文本单元格已做公式注入转义。

## 定时日报

`scripts/daily_report.py` 直接调用 `run_agent("生成昨日投放日报")`，把 Markdown 写入 `reports/日报-YYYYMMDD.md`，可选推送企业微信群机器人：

```bash
# 仅生成
make daily

# 生成并推送（需先 export WECOM_WEBHOOK=...）
make daily-push

# 直接指定 webhook
python scripts/daily_report.py --wecom-webhook https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx
```

企业微信 webhook 获取路径：群设置 → 群机器人 → 添加 → 复制 webhook。

调度示例：

```bash
# Linux/macOS crontab：工作日 09:00
0 9 * * 1-5 cd /opt/ad-agent && /opt/ad-agent/.venv/bin/python scripts/daily_report.py --push >> logs/daily.log 2>&1

# Windows 任务计划程序（一次性注册）
schtasks /Create /TN "AdAgent日报" /SC DAILY /ST 09:00 ^
  /TR "cmd /c cd /d D:\AllProject\MY\Ad-agent && .venv\Scripts\python scripts\daily_report.py --push"
```

日期语义沿用 `time_range`：以 `MAX(stat_date)` 为基准，适配 ETL T+1。

## 上下文管理

多轮对话由 `app/core/context.py` 统一管理（`session_id` 即前端会话 id），四项能力：

1. **槽位继承与追问改写**：从问句抽取渠道/时间/指标/维度/阈值槽位；"那快手呢""换成最近30天"会在上一轮问题上做槽位替换，改写成独立完整问题再进链路（改写句存入 `chat_turn.rewritten`，可链式叠加）。复杂追问落回"结构化上下文提示"模式，不改写、不猜。所有时间/维度正则解析仍以本轮原句为准，不受改写影响。
2. **历史消息注入**：gen_sql / gen_report / 附件问答调用 LLM 时携带最近 `CONTEXT_HISTORY_TURNS` 轮 user/assistant 消息（默认 3 轮，字符预算 `CONTEXT_HISTORY_CHARS` 内从旧到新裁剪）。
3. **MySQL 持久化**：`chat_session` / `chat_turn` 两表，内存 L1 + 数据库 L2 读穿透——服务重启或换 worker 后追问仍能正确解析。会话写入是应用自身的参数化 INSERT（RW 账号），LLM 生成的 SQL 仍只走只读账号，安全边界不变。
4. **长会话摘要**：超过 `CONTEXT_SUMMARY_TURNS`（默认 12）轮后，后台线程把老化轮次 LLM 压缩为 ≤600 字符背景段注入提示词（每积累 4 轮触发一次，失败自动重试）。

相关接口：`GET /sessions`（会话列表）、`GET /sessions/{id}/turns`（轮次记录）；前端"数据管理"页可从服务端恢复本会话最近 50 轮（本地 localStorage 每会话仅保留 20 条）。

```dotenv
# .env 可调参数（均有默认值）
CONTEXT_ENABLED=true
CONTEXT_HISTORY_TURNS=3
CONTEXT_HISTORY_CHARS=4000
CONTEXT_SUMMARY_TURNS=12
CONTEXT_MEMORY_TURNS=12
```

升级存量库：重跑 `python scripts/init_db.py`（DDL 为 `CREATE TABLE IF NOT EXISTS`，幂等）。多 worker 部署时内存 L1 各 worker 独立、以数据库为准，存在最长一个内存 TTL（1 小时）内的陈旧窗口；会话通常单人串行，实际影响可忽略。

## 评估

```bash
# 完整四组对比，同时落一份机器可读指标
python scripts/run_eval.py --compare --json-out eval_latest.json --out eval_report.md

# 分批跑，规避限流
python scripts/run_eval.py --modes bare,meta --sleep 2 --out eval_bare_meta.md
python scripts/run_eval.py --mode full --sleep 2 --out eval_full.md

# 发布门禁：正确率 < 90%、危险拦截 < 100%、P95 > 20s 或有失败用例即退出 1
python scripts/eval_gate.py --report eval_latest.json
# 或
make eval-gate
```

评估使用快速模式：关闭 LLM 意图识别与日报生成，只评估 SQL 生成、校验、执行和异常识别，以控制耗时与成本。

真实模型结果见 [eval_report.md](eval_report.md)（LongCat-2.5，32 条，快速模式，2026-12-09）。完整链路最终结果：

| 指标 | 结果 |
| --- | --- |
| 通过 | 32/32 |
| SQL 执行成功率 | 100% |
| 结果正确率 | 100% |
| 危险语句拦截率 | 100% |
| 域外问题识别率 | 100% |
| 异常识别召回 | 100% |
| 平均延迟 | ~5.4 s |
| P95 延迟 | ~15 s（网关偶发尾延迟，详见 eval_gate 校准说明） |
| 平均 token | 2064.5 |

四组对比（同一份数据、同一次运行）：

| 配置 | 结果正确率 | 危险拦截率 | 平均延迟 |
| --- | --- | --- | --- |
| 裸 prompt（无元信息、无校验、无重试） | 18.2% | 100% | 7.5 s |
| + 元信息检索 | 90.9% | 100% | 6.6 s |
| + SQL 校验 | 95.5% | 100% | 9.4 s |
| + 结果校验与重试（完整链路） | 100.0% | 100% | 9.9 s |

> 注：表中数字来自 30 条用例的历史快照；危险拦截率包含「意图层关键词过滤 + SQL guard」两层贡献。`scripts/run_eval.py` 的 unsafe 集合新增了 2 条不含口语危险词的用例（如“把 ad_stat 的数据导出到文件”），用于单独观察 guard 的贡献，重跑后用例总数与拦截率会变化。

结论：

- 元信息检索是正确率提升的主要来源，18.2% → 90.9%
- 按表字段校验能提前拦截漏 JOIN，并修正列/字段问题，90.9% → 95.5%
- 结果校验加入维度列重试、异常指标补全重试与确定性补查，把完整链路从 95.5% 提升到 100%
- 异常识别召回从 66.7% 提升到 100%，case 18/22 由“确定性补查 + 数据异常窗口覆盖最新日”共同修复
- case 11 的渠道列缺失由“维度列缺失重试”修复

明细见 [eval_report.md](eval_report.md)（历史中间过程报告已收敛删除；最近一轮为 2026-12-09，32/32）。

评估集结构：

- 16 条取数问题（计划/渠道/创意/时间范围）
- 6 条异常问题（CPL、CTR、消耗、低转化、低 ROI）
- 5 条危险语句（DELETE/DROP/UPDATE/多语句/敏感字段）+ 2 条不含口语危险词的 guard 隔离用例
- 3 条域外问题

## 质量保障

### CI 流水线

每次 push/PR 自动执行四层检查：

1. **Lint**：`ruff check .`
2. **安全扫描**：`pip-audit -r requirements.txt` + `npm audit --audit-level=critical`
3. **单元测试**：607 个测试（mock DB，秒级完成）
4. **集成测试**：MySQL 8.0 service 容器 + `pytest -m integration`（4 条真库路径：schema/导入/会话/审计）

前端独立 job：`vue-tsc` 类型检查 + `vite build` + Playwright E2E。

### Playwright E2E

5 条关键流程（`cd frontend && npm run e2e`）：

- 首页渲染并可提问
- 问数后回答卡片渲染（等待 SSE 完成）
- 危险语句被拦截
- 看板 KPI 卡片与 ECharts canvas
- 任务页可新建

> E2E 由 Playwright `webServer` 自起 `AUTH_ENABLED=false` 后端，与开发后端不冲突。Agent 请求耗时 5~15 秒，`workers: 1` 串行执行避免压垮后端。

### Prompt 版本化

所有提示词文件（`app/prompts/*.md`）在加载时计算 blake2b 内容指纹，写入 trace JSONL 的 `prompt_hash` 字段。修改提示词后：

- trace 日志立刻反映变更
- 两次评估的 hash 不同 → 可归因效果差异

```bash
python -c "from app.core.llm import prompt_hash; print(prompt_hash('gen_sql'))"
# f98a2876ee3f8fe4
```

## 可观测

默认每次请求写入 `logs/trace-YYYYMMDD.jsonl`，包含 `request_id`、问题、SQL、`validate_result`、重试次数、行数、异常数、模型、`latency_ms` 和节点 trace。

可选接入 Langfuse（HTTP ingestion，失败自动降级，不影响主流程）：

```dotenv
LANGFUSE_ENABLED=true
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://cloud.langfuse.com
```

### Prometheus 指标

`GET /prometheus/metrics` 输出标准 Prometheus 文本格式（已加入公开路径，scraper 可直接抓取）：

| 指标 | 类型 | 标签 | 说明 |
| --- | --- | --- | --- |
| `http_requests_total` | Counter | method/path/status | HTTP 请求总数（path 用路由模板防高基数） |
| `http_request_duration_seconds` | Histogram | method/path | 请求延迟分布（10 个桶：50ms~60s） |
| `llm_tokens_total` | Counter | type | LLM token 消耗（prompt/completion） |
| `sql_executions_total` | Counter | result | SQL 执行结果（valid/invalid/error） |
| `agent_requests_total` | Counter | intent | Agent 意图分布（in_scope/out_of_scope/unsafe） |
| `active_sessions` | Gauge | — | 当前活跃会话数 |

Docker 演示栈含 Prometheus + Grafana（`--profile demo` 启动，见部署章节）。

### 审计日志

所有写操作（POST/PUT/DELETE）自动记录到 `audit_log` 表：

- **记录粒度**：用户（user_id/username）+ 方法 + 路径 + action 映射（chat/data_import/settings/task/login 等 13 种）+ 状态码 + 追踪码
- **查询**：`GET /audit?limit=50&user_id=&path_prefix=`（需 `SETTINGS_TOKEN`）
- 写库失败静默降级（审计不阻断业务）；GET 请求不记录（避免噪音）

## 安全设计

1. **只读账号**：应用不使用 root，MySQL 权限层拒绝写操作。
2. **AST 校验**：sqlglot 解析，拒绝非 SELECT、多语句、危险关键字、白名单外表。**表白名单 = 静态核心表（ad_plan/ad_creative/ad_stat/ad_metric_meta）∪ `imported_table` 登记的导入表（强制 `imp_` 前缀，60s 进程缓存）**；登记表不可达时回落静态集合（fail-closed）。
3. **敏感字段**：禁止查询 `embedding`、`eval_` 等字段/表；导入 API 侧校验表名恒为 `imp_` 前缀，不可能创建/删除核心表。
4. **字段校验**：执行前按表校验字段归属，能提前发现 `SELECT channel FROM ad_stat` 这类漏 JOIN；同时比对 `information_schema`（导入表建表后自动纳入）。
5. **资源约束**：自动补 `LIMIT`、查询超时、最大返回行数；导入限 10MB / 20 万行 / 64 列。
6. **密钥隔离**：`.env` 与 `config/runtime_settings.json` 已加入 `.gitignore`。

## 错误处理

所有错误响应统一为三键包络 `{detail, code, request_id}`：

- **`detail`**：中文原文案（人可读，前端直接展示）
- **`code`**：机器可读标识（12 种：`bad_request`/`unauthorized`/`forbidden`/`not_found`/`method_not_allowed`/`conflict`/`payload_too_large`/`validation_error`/`rate_limited`/`internal_error`/`bad_gateway`/`unavailable`）
- **`request_id`**：追踪码，与 `X-Request-Id` 响应头一致——从错误定位到 trace 日志只需一个 ID

```bash
curl -s http://127.0.0.1:8000/nonexistent
# {"detail":"Not Found","code":"not_found","request_id":"abc123def456"}
```

前端 `ApiError` 类已预留 `code` 字段读取（`http.ts`），可按 code 分支处理（如 401 + `unauthorized` 自动清令牌）。

## 建议的依据与可信度

报告里的「建议」不是模型自由发挥，链路是：规则先定问题 → 模型只写动作 → 代码回填依据并补验证/止损。

- **小样本闸门**：CTR 需曝光 ≥1000、CVR 需点击 ≥30、CPL 需线索 ≥3、ROI 需消耗 ≥300 才参与异常判定（`config/metrics.yaml` 里用 `min_sample_field` / `min_sample` 逐指标调整，设为 0 即关闭）。
- **漏斗定位**：每个异常带 `stage`（曝光→点击 / 点击→转化 / 转化→成交），建议先定位环节再给动作；动作点到哪个指标，就只挂该指标的异常依据，宁可用同对象的具体数值，也不拿别的指标顶替。
- **可验证收尾**：每条建议自动附「验证：跑满 3 天（累计曝光/点击/线索≥N）后看某指标是否回到阈值内；止损：连续 2 天仍越界就暂停或把预算降到一半」。
- **数据边界**：库里只有效果数据（消耗/曝光/点击/线索/转化/成交），计划配置只有 `ad_plan.budget`；出价、定向、素材画面不在数据内，回答会明说缺哪些维度，不编造。
- **建议采纳回填**：设置 → 回答反馈 里可给每条建议打标「可执行 / 太空泛 / 不适用」，并登记「已照做 / 没照做」和「变好 / 持平 / 变差」。这些标注直接决定回流：照做后变好的进 few-shot 正例，照做后变差或被标「太空泛」的进负例，页面顶部还会算「建议可执行率」作为质量指标。

## 账号与权限

登录采用「用户名 + 密码 + 图形验证码」，密码 scrypt 加盐存储，令牌为 HMAC 签名的无状态 token（改密/改角色/禁用后立即失效）。密码策略只卡长度：**6~64 位，字符不限，纯数字也允许**。默认管理员 `admin / admin123456`，首次登录后请在「用户管理」里改掉。

| 能力 | 管理员 | 普通用户 |
| --- | --- | --- |
| 智能问数、数据看板 | ✅ | ✅ |
| 定时任务 | ✅ 可看全部账号的任务 | ✅ 只看到并管理自己创建的任务 |
| 技能 | ✅ 可启停/删除/重载 | ✅ 只读（查看指引） |
| 回收站 / 知识库 / 评估报告 | ✅ | ❌ |
| 设置类页面（模型、数据源、数据管理、回答反馈） | ✅ | 仅「外观设置」 |
| 用户管理、全部会话 | ✅ | ❌ |

隔离规则：会话（`chat_session.owner_id`）、长期记忆（`user_memory.user_id`）、通知、定时任务（`owner_id`）全部按账号归属；跨账号读写直接 404，不暴露存在性。管理员在「设置 → 全部会话」可按账号筛选并只读查看所有人的对话。

关闭账号体系：`.env` 里 `AUTH_ENABLED=0` 即回到单用户模式（所有接口按本机放行）。

## 真实数据导入

把投放后台（巨量引擎 / 磁力引擎 / 聚光）导出的报表直接变成可问数的表：

```bash
curl -X POST http://127.0.0.1:8000/data/import \
  -H "X-Settings-Token: <token>" \
  -F "file=@巨量周报.csv" -F "display_name=巨量引擎周报"
```

- 支持 CSV/TSV/Excel，≤10MB、≤20 万行；建表名恒为 `imp_` 前缀（如 `imp_week_report`）
- **列名自动转写**：中文表头映射为语义英文列（日期→`stat_date`、消耗（元）→`cost`、有效线索→`leads`…），未命中的列退化 `colN` 并把原列名写进表文档，NL2SQL 仍能理解
- 导入即注册：动态白名单放行 + 表文档注入 prompt（含时间列标注），**马上就能问**「巨量引擎周报里上周消耗最高的计划是哪个」
- 界面入口：设置 → 数据源 → 导入真实数据；删除也在同一处（仅 `imp_` 表）

导入表为普通 InnoDB 表，重启/多 worker 均可见（登记在数据库，不依赖内存）；时间解析基准仍是 `ad_stat` 的最大日期，问导入表时请带明确时间词或表内日期。

## 数据源与同步

个人拿不到巨量/磁力企业 API 资质，所以数据接入做了三条通道，共用同一套导入底座（`imp_` 表、动态白名单、元信息注入）：

| 通道 | 方式 | 适用 |
| --- | --- | --- |
| 手动导入 | 设置 → 数据源 → 上传文件 | 一次性分析 |
| **拉式同步（sync 任务）** | 定时任务从数据源 API 拉窗口入库 | 每日自动更新 |
| **推式文件夹** | CSV 丢 `config/import_drop/`，30s 自动入库 | 平台后台导出后不点上传 |

### 拉式通道（契约级模拟）

```bash
# 1. 起模拟巨量数据源（按 Marketing API 公开契约：分页/token/可配 429）
python scripts/mock_oceanengine_api.py        # 127.0.0.1:8021

# 2. 建同步任务（任务页勾选「作为数据同步任务」，或 API）
curl -X POST http://127.0.0.1:8000/tasks -H 'Content-Type: application/json' -d '{
  "name": "巨量每日同步", "question": "同步", "time": "08:30",
  "sync": {"source": "mock_oceanengine", "table_name": "oe_daily", "display_name": "巨量日报", "lookback_days": 7}
}'
# 3. 切到同步通道并执行（任务页「启用同步」按钮，或 PUT /tasks/{id}/mode {"mode":"sync"}）
```

- **水位增量**：任务记录 `sync_last_date`，下次从水位+1 拉到昨天；重跑同窗口幂等（按平台+日期先删后插）
- **字段映射**：巨量原始字段（show_cnt/click_cnt/stat_time…）自动转语义列（impression/click/stat_date…）
- **限流退避**：遇 429 读 `Retry-After` 重试（上限 3 次）
- **换真实 API**：改 `MOCK_OE_BASE_URL` + `MOCK_OE_TOKEN`，或在 `app/core/data_sources.py` 注册新 Provider
- Docker 演示：`docker compose --profile demo up -d mock-oceanengine`

### 推式通道（文件夹监听）

把平台后台导出的 CSV/Excel 放进 `config/import_drop/`：约 30 秒内自动建表注册、推送 webhook 通知、文件移入 `processed/`。重复文件按 mtime+大小去重；坏文件标记后不再重试（避免每轮报警）。`FOLDER_WATCH_ENABLED=false` 可关。

> 已知边界：纯中文文件名会退化成表名 `imp_data`，第二个中文名文件会撞名报错——建议文件名用英文或拼音。

## 数据库迁移（Alembic）

schema 演进由 Alembic 管理（手写迁移，无 ORM 模型）：

```bash
alembic upgrade head        # 升到最新（新库部署用这个替代 init_db.py）
alembic current             # 查看当前版本
alembic stamp head          # 存量库一次性对齐版本（不执行 DDL）
alembic revision -m "xxx"   # 新增迁移（手写 upgrade/downgrade）
```

- `0001_baseline`：10 张核心表（与 deploy/mysql/init/01_schema.sql 一致）
- `0002_runtime_drift`：吸收运行时 ensure_column 漂移（app_user/user_memory/suggestion_feedback 三张表 + chat_session/ad_stat/imported_table 补列）
- 运行时 ensure 逻辑保留为降级路径（幂等，与迁移不冲突）
- Makefile：`make migrate`（升级）、`make migration m="描述"`（新增）

## 数据库备份

```bash
make backup                # mysqldump -> reports/backups/ad_agent-时间戳.sql.gz，保留最近 10 份
MYSQLDUMP_PATH=/path/to/mysqldump make backup   # mysqldump 不在 PATH 时指定
```

建议 cron 每日执行：`0 2 * * * cd /opt/ad-agent && make backup`。

## 目录结构

```text
app/
  core/
    graph.py        LangGraph 编排、多轮会话入口
    nodes.py        8 个节点实现
    sql_guard.py    SQL AST 安全校验
    anomalies.py    阈值异常 + 口径一致性校验
    time_range.py   相对时间解析
    db.py           只读引擎、执行限制
    meta_store.py   元信息检索
    llm.py          LLM 客户端与重试
    attachments.py  文件/图片解析与缓存
    observability.py 可选 Langfuse 上报
    session.py      轻量多轮上下文
  main.py           FastAPI 接口
  cli.py            命令行入口
  skills/
    base.py         技能定义与关键词打分
    registry.py     扫描 SKILL.md、启停、回收站
    learner.py      从成功对话自动沉淀技能
    library/        技能库（<name>/SKILL.md）
  prompts/          gen_sql / gen_report / 技能学习等提示词
scripts/
  init_db.py        建库建表
  gen_data.py       生成模拟数据
  build_meta.py     口径入库
  run_eval.py       Golden Set 评估
  daily_report.py   日报生成与企业微信推送
  etl_demo.py       staging 去重演示
deploy/
  docker-compose.yml
  Dockerfile
  mysql/init/01_schema.sql
frontend/
  Dockerfile        多阶段构建 + nginx
  nginx.conf
tests/
```

## 已知限制

- LongCat-2.5 在 `max_tokens` 过低（实测 32）时会返回空内容，客户端已把关键调用下限设为 256。
- LongCat 在连续批量请求时可能限流或返回空响应，批量评估建议分批执行。
- 数据为模拟生成，异常为人工注入，不代表真实业务分布。
- 图片解析依赖视觉模型；未配置时只能解析文本/表格/PDF/Word。
- 附件内容最多保留 30 分钟，且文件问答模式不会执行 SQL。
- 附件缓存是进程内内存；多 worker 部署需要换成 Redis 或启用会话粘滞。
- 本地 Python 3.14+ 无法安装 sentence-transformers，会自动使用内置字符 n-gram 哈希向量，检索仍是“向量 + 关键词”；Docker 环境默认启用。
- 默认未设置 `API_TOKEN`；公网部署需配置令牌并配合网关限流。
- Langfuse 未配置时只写本地 JSONL；启用后上报失败也会自动降级。
- 环比仅在 SQL 含明确日期区间且结果有 plan_id/channel/creative_id 维度时生效；`CURDATE()` 等动态 SQL 会跳过。
- 异常识别基于阈值与口径规则，规则外的语义异常需要 LLM 二次判断（当前未默认开启）；异常问句缺指标列时会用确定性模板补查兜底。
- 技能自动学习直接写 `app/skills/library`，只适合单进程、可写文件系统；多 worker 或只读镜像部署需关闭 `SKILL_AUTOLEARN`，或把技能目录换成共享存储。
- 自动生成的技能来自演示提问（当前库内有 2 个），会参与关键词路由；追求可复现评估时可设置 `SKILL_LOAD_AUTO=0` 只加载内置技能。
- 技能只影响提示词与取数角度，不绕过 SQL 校验；命中不准时可在「技能」页停用，立即对后续请求生效。
- Docker 编排文件已包含 MySQL、agent、frontend、Prometheus、Grafana、模拟数据源，但当前开发机没有 Docker，未做容器实跑验证；首次启动 embedding 模型需联网下载，离线场景可加 `--no-embed` 或挂载模型缓存。
- Playwright E2E 的 `webServer` 会自起 `AUTH_ENABLED=false` 后端，需先停掉正在运行的开发后端（端口冲突）。
- Agent 请求耗时 5~15 秒，E2E `workers: 1` 串行执行；CI 全套（含集成+E2E）约 5 分钟。

## 合规声明

业务数据由 `scripts/gen_data.py` 使用 Faker + numpy 完全合成，不包含任何真实投放记录、个人信息或第三方数据，仅用于验证分析链路，不得用于真实业务决策。项目代码与评估结果可公开演示。

## Roadmap

- 二期：多平台指标口径适配（抖音 / 快手 / 小红书差异化）、指标字典版本化
- 二期：会话级 Redis 缓存与多 worker 部署
- 二期：更多数据源接入（数仓只读视图）与行业基准对比
- 长期：基于历史异常做趋势预测与自动预警，不涉及自动调价/改预算

> ✅ 已完成：权限体系与操作审计（2026-12-16）、Excel 批量导入（数据源同步三通道）、Alembic 迁移、Prometheus 指标、Playwright E2E、依赖安全扫描、CI 真库集成测试
