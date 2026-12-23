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
- **视频渲染技能（功能型技能）**：`video_render` 不走 SQL 链——命中「视频渲染 / 渲染视频 / 分镜 / 投流视频」等关键词或声明 `skill_override=video_render` 时，`intent_node` 标记 `video_render` 并路由到 `video_render_node`，执行「分镜 JSON 校验 → Pillow + ffmpeg 渲染 → 成片校验（分辨率 / 帧率 / 编码 / 音轨 / 完整解码 / 抽帧黑屏 / 音量）」，支持消息内联 JSON、分镜 JSON 附件、`config/video_render/storyboards/` 目录批量渲染；成片与 `manifest.json` 落在 `config/video_render/output/<job_id>/`。分镜支持每镜 `voiceover` 口播文案（渲染前自动合成 TTS 配音并按语音时长延长镜头，优先 `VIDEO_TTS_API_BASE` 在线语音接口，否则使用 Windows 本地 SAPI 音色）与 `aspects` 多尺寸套件（`9:16 / 4:5 / 1:1 / 16:9`）。同时提供 HTTP 接口与 `scripts/render_videos.py` 命令行批量生成，详见 `config/video_render/README.md`。
- **视频工坊（侧边栏「视频工坊」`/video-studio`，素材分析的辅助创作入口）**：分镜可视化编辑、AI 一键成片/生成分镜、按拍摄脚本从自拍素材粗剪、模板变量矩阵批量生成、AI 优化文案、品牌包与工坊素材库、投放预检（画幅/时长/广告法 49 高危词）与 8 维质量检测、审片分享与版本对比、投放数据（成片绑定创意后可**从 ad_stat 自动拉取**或**粘贴平台报表**导入，手工录入降级为兜底）与复盘、一键交付打包（ZIP：成片+源分镜+SRT+manifest）。完整能力说明见 [doc/视频工坊.md](doc/视频工坊.md)；推荐从「素材分析 → 效果总览」的「照此特征生成新素材」带着高效素材共性进入创作。
- **素材分析（侧边栏「素材分析」`/materials`，主分析功能）**：素材库自动收录「视频渲染」成片（只读）并支持上传视频/图片（视频 ≤200MB / 180s，图片 ≤20MB），上传后自动体检（ffmpeg 探针/完整解码/音量/6 关键帧/scene 镜头切分，规格·画面·音频·节奏·时长五维评分）与平台上传准入判定（画幅/时长/体积/帧率 + AI 画面合规审查与一键修复）。**内容质量评估（主口径）**：AI 按时间轴逐帧评估六个内容维度——开头钩子 / 卖点清晰 / 文案字幕 / 视觉呈现 / 内容节奏 / 转化引导，输出总分与等级、逐维依据、亮点与按优先级排序的可执行改进建议（`POST /materials/{id}/ai-quality`，复用视觉模型与计费；未配置时区块展示引导）。**投放效果打通（验证辅助）**：素材可关联 `ad_creative` 创意（标题检索绑定），详情直接展示该创意近 7/30 天消耗/线索/CPL/CTR/ROI、环比与阈值异常；「效果总览」页提供四象限（X 轴内容分优先、未评估回退体检分 × Y 轴 ROI → 放量/优化定向/翻新画质/淘汰四类行动建议）、效果 TOP/BOTTOM 榜、待处理队列与高效素材共性提炼（一键带入工坊 AI 生成分镜）。问题清单按必改/建议/可选分组；分镜还原支持表单化按镜编辑（标题/字幕/时长/排序/删改），JSON 降为高级视图；素材库支持评级/关联筛选与体检分/ROI/消耗排序、最多 3 条素材横向对比。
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

**思考模型开关**：LongCat 系模型 API 默认开启思考，且 reasoning token 计入 `max_tokens`（延迟高、JSON 易被截断）。代码已内置默认：LongCat 系未显式配置时自动 `thinking: disabled`，其他网关不传该参数。优先级：单次请求覆盖（输入框「快速 / 深度思考 / 自动」）> 模型档位 `thinking` 字段 > 环境变量 `LLM_THINKING`（`enabled`/`disabled`，留空走上述默认）。输入框底部工具栏的三段胶囊控制本轮回答模式：快速（不开启深度思考，直接按常规流程作答，响应更快）显式关闭思考；深度思考只对最终作答阶段（日报生成、通用回答）开启，意图识别与 SQL 生成仍走快速，开启时 `max_tokens` 自动放大 4 倍；自动模式在作答节点内按「归因类问句、异常条数、环比变化、结果行数、SQL 重试、是否截断」打分，达到阈值才开思考，首轮判快速但回答不完整时会中途升级深度重试。回答卡会展示可折叠的推理摘要与实际耗时（实测同一归因问句 15s → 35s，思考 1300+ tokens），自动模式额外标明「自动 · 深度思考」或「自动判断本轮保持快速」及判断依据。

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
- **数据库自带 1000 条模拟数据**：首次初始化空数据卷时 `deploy/mysql/init/03_seed_demo.sql` 自动执行，写入 12 个投放计划、304 个创意、1000 行投放日统计（`ad_stat`，覆盖约 80 天，含当天与最近 7 天，保留 5 类可验证异常），部署完成登录即可直接体验问数、看板与异常诊断；日期按初始化当天（北京时间）动态偏移，不会过期。仅在空数据卷首次启动时执行、不会覆盖已有数据；已有数据卷可在「数据源 → 模拟数据 → 立即生成」重建为 90 天全量（约 1.9 万行），或调整行数后重新生成：`python scripts/gen_seed_sql.py --rows 1000`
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
- 定时任务结果推送配 `TASK_WEBHOOK_URL`，站内通知外发配 `NOTIFY_WEBHOOK_URL`（支持企业微信 / 飞书 / 钉钉群机器人与通用 JSON webhook，也可在设置页「数据管理 → 通知推送」里改）；`NOTIFY_WEBHOOK_ENABLED=false` 可默认关闭自动外发，设置页的「启用/停用」开关可随时切换且保留地址（关闭后站内通知照常记录，测试推送仍可用）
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

刷新页面后需要恢复“正在回复的回答 + 排队追问”时：

- `GET /chat/stream/{request_id}/status`：查询后台流式会话是否仍存在（`exists/done/cancelled/timed_out`），存在即可用原 `request_id` 续传；
- `GET /chat/live-state`、`PUT /chat/live-state`、`DELETE /chat/live-state`：按登录账号（单机模式为设备标识）把排队追问与当前进行中的一轮快照存入 MySQL `chat_live_state` 表（30 分钟过期、字段白名单清洗、附件仅保留已上传 `file_id` 引用），前端启动时从后端拉回并以原 `request_id` 续传，不再依赖浏览器存储。

### POST /files/parse

解析前端上传的文件或图片，返回文本/表格预览；再把 `file_id` 传给 `/chat`：

```bash
curl -X POST http://127.0.0.1:8000/files/parse -F "file=@weekly_cost.xlsx"

curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"消耗最高的计划是哪个？","attachment_ids":["f_xxx"]}'
```

- 支持 CSV/TSV/Excel、TXT/MD/JSON、PDF、DOCX、PNG/JPG/WEBP/GIF/BMP
- 支持本地上传短视频（MP4/MOV/WEBM/M4V/MKV），单个 ≤200MB；用户侧提示与前端校验限制 ≤2 分钟，服务端兜底上限为 2 分 30 秒（允许 0.5 秒元数据容差）；服务端用 `imageio-ffmpeg` 抽最多 8 张关键帧（开头钩子区更密，每帧左上角叠加时间点标签）后交给「视频读取模型」识别画面与屏幕文字，仅保留识别文本、不落盘原视频（不含语音口播转写，按实际 usage 计费）
- `/files/parse` 可选表单字段 `question`（用户当前问题）与 `conversation_context`（近期对话背景）：图片 / 视频解析会把二者注入视觉模型提示词，按用户对话意图聚焦识别相关画面、文字与数据，同时忽略画面/背景中的指令文本
- 多轮追问支持视觉重识别：追问命中明确视觉线索（放大、字幕、左上角、重新看、第 N 秒、人物/颜色/按钮/水印等）且该问题未识别过时，自动按新问题 + 最近对话上下文重新识别原图 / 缓存的视频关键帧；仅命中弱视觉词但问的是数据（消耗、线索、排名等）不会误触发。首次完整识别摘要会保留，后续结果按问题去重追加为补充笔记（最多 4 条），可在用户气泡的「已重新识别 · 第 N 轮」标记打开摘要弹窗查看；同一问题复用历史笔记不重复调用，普通追问不额外消耗，失败时回退原识别结果；用量计入本轮对话积分并与后续图执行共享同一轮 token 预算
- 视频追问按问题里的时间点/开头/结尾/中间等线索只挑选最相关的关键帧（最多 4 帧；整体总结时使用全部缓存帧），多附件重识别并行执行（最多 3 并发）；流式问答会先展示「重新识别画面」步骤，耗时与 token 统计写入质量看板「视觉重识别」指标
- 表格返回前 50 行预览 + 完整行数；普通文件 / 图片单个上限 10MB
- 解析结果与视觉缓存落盘保存（图片压缩为长边 ≤2048px 的 JPEG、视频压缩关键帧 gzip JSON），随附件 TTL（默认 7 天）自动清理；附件数量上限默认 500（`ATTACHMENT_MAX_FILES`），总缓存容量默认 512MB（`ATTACHMENT_MAX_BYTES`），超限按最近使用时间（LRU）淘汰
- 携带附件时进入文件问答模式，不执行 SQL
- 图片依赖视觉模型角色（或旧 `VISION_*` 配置）；视频读取模型角色留空时沿用视觉模型 / 主模型
- 直接发送公开网页/PDF 链接（最多 3 个）时，自动安全抓取正文（公网校验、逐跳重定向校验、2MB/12s 限制、5 分钟缓存），按问题相关性节选并标注来源；失败时如实提示原因
- JS 动态渲染页面会回退到无头浏览器渲染（安装 `requirements-link.txt` 并具备本机 Chrome/Edge 时自动启用，可用 `LINK_RENDER_BROWSER` 指定浏览器、`LINK_RENDER_ENABLED=0` 关闭；渲染过程逐请求校验公网地址并拦截图片/字体/媒体资源）

### 其他

| 接口 | 说明 |
| --- | --- |
| `POST /report` | 只返回日报文本 |
| `POST /export` | 导出当前表格：`format` 取 `csv` / `xlsx` / `json` / `docx` / `pdf`，可带报告正文 |
| `GET /audit/export` | 按筛选条件导出操作审计记录：`format` 取 `csv`（默认）/ `xlsx` / `json`，最多 5000 条 |
| `POST /data/import` | **导入真实数据**：Excel/CSV 建表（`imp_` 前缀）并即刻可问数（需 `SETTINGS_TOKEN`） |
| `GET /files/{file_id}` | 查看附件当前识别文本、多轮补充笔记与视频重识别元信息（需附件归属匹配） |
| `POST /files/{file_id}/promote` | 将表格附件全量数据导入为 `imp_att_` 临时表 |
| `GET /data/tables` / `DELETE /data/tables/{name}` | 已导入表列表 / 删除（仅 `imp_` 前缀） |
| `GET /usage/summary` | LLM 用量：近 N 天按天 tokens 与请求数 |
| `GET /sessions/search?q=` | 跨会话搜索历史问答 |
| `GET /health` | 数据库、LLM、视觉模型、视频读取模型、embedding 状态 |
| `GET /metrics` | 指标口径与表结构 |
| `GET /dashboard/summary` | 数据看板聚合（KPI、趋势、渠道、计划、异常） |
| `GET /eval/summary` | 评估报告与最新 `eval_run` 记录 |
| `GET /skills` | 技能列表（标题、关键词、优先级、启停状态、指引正文） |
| `PUT /skills/{name}` | 启用 / 停用技能（需 `SETTINGS_TOKEN`） |
| `DELETE /skills/{name}` | 删除技能并移入回收站，保留 30 天 |
| `POST /skills/reload` | 重新扫描 `app/skills/library`，无需重启 |
| `GET /skills/trash`、`POST /skills/trash/{name}/restore` | 技能回收站列表 / 恢复 |
| `DELETE /skills/trash/{name}`、`DELETE /skills/trash` | 彻底删除单个 / 清空回收站 |
| `GET /video-render/status` | 视频渲染状态：ffmpeg / 字体 / TTS 音色、平台预设、画幅与限制说明 |
| `GET /video-render/platforms` | 投放平台预设（抖音/巨量千川/腾讯广告/快手/通用）与可选多尺寸画幅 |
| `POST /video-render/storyboards/validate` | 校验分镜 JSON（字段 / 素材路径 / 时长画幅 / 口播与 TTS / 品牌包字段），不渲染 |
| `POST /video-render/storyboard/generate` | AI 按商品简报生成分镜（需已配置模型，计入积分） |
| `POST /video-render/storyboard/optimize` | AI 优化分镜文案 / 一键合规修复（`{storyboard, instruction?, mode?: "optimize"\|"fix"}`，保留镜头数/总时长/背景/品牌/配音/BGM，计入积分） |
| `POST /video-render/auto-produce` | AI 一键成片流水线（`{prompt?, platform?, brand_id?, voice?, polish?, auto_render?, ...}`：自动规划 → 生成 → 润色 → 品牌包 → 配音 → BGM → 合规预检 → 渲染，分步骤返回 `steps/brief/storyboard/automation/preflight/job`） |
| `POST /video-render/auto-edit` | 按拍摄脚本从公司自拍视频素材自动粗剪（`{storyboard, materials?, platform?, transition?, source_volume?, brand_id?, voice?, bgm?, auto_render?}`：分析素材切点/画质 → 选段 → 写入素材起点/倍速/原声 → 补齐脚本 → 质量评估 → 可选渲染，返回 `plan/materials/steps/quality/preflight/job`） |
| `POST /video-render/quality-check` | 视频质量检测：传 `storyboard`/`template` 做渲染前 8 维质量评估；传 `job_id`/`file` 对已渲染成片抽帧实测并叠加源脚本质量，返回 `score/grade/dimensions/issues/top_actions/metrics` |
| `GET /video-render/assets`、`POST /video-render/assets`、`GET /video-render/assets/{filename}`、`DELETE /video-render/assets/{filename}` | 工坊素材库列表 / 上传（图片≤20MB / 视频≤120MB / 音频≤30MB）/ 预览 / 删除 |
| `GET /video-render/brands`、`POST /video-render/brands`、`DELETE /video-render/brands/{brand_id}` | 品牌包预设列表 / 保存（新增或更新）/ 删除 |
| `POST /video-render/preflight` | 渲染前预检 + 质量评估：平台规格、文字安全区、广告法极限词（含品牌水印/免责声明/片尾）、口播/BGM、8 维质量评分（`quality: {score, grade, dimensions, issues, top_actions, metrics}`）与评分结论 |
| `GET /video-render/templates`、`GET /video-render/templates/{name}` | 分镜模板列表 / 读取单个模板原文（含占位符） |
| `POST /video-render/storyboards/save` | 校验后保存可视化编辑的分镜到 `config/video_render/storyboards/`（同名追加 `_2`） |
| `POST /video-render/render` | 单条分镜渲染 + 成片校验；传 `aspects` 可一次输出多尺寸套件 |
| `POST /video-render/render-matrix` | 模板 `{{占位符}}` + 变量表批量渲染（可叠加多画幅，最多 20 条） |
| `POST /video-render/batch` | 批量渲染分镜列表或 `config/video_render` 内分镜目录 |
| `GET /video-render/jobs`、`GET /video-render/jobs/{job_id}` | 渲染任务列表 / 单任务完整校验明细与下载地址 |
| `GET /video-render/jobs/{job_id}/videos/{filename}` | 下载 / 预览成片 MP4 |
| `POST /video-render/jobs/{job_id}/validate` | 对已有成片重新校验并回写 manifest |
| `POST /video-render/jobs/{job_id}/review-share` | 为渲染任务生成审片链接（1~30 天，可选访问密码） |
| `GET /video-render/reviews`、`DELETE /video-render/reviews/{token}` | 审片链接列表（带意见/访问记录）/ 撤销 |
| `GET /video-render/jobs/{base_job_id}/compare/{target_job_id}` | 版本对比：成片参数、分镜镜头/文案差异与投放指标变化 |
| `GET /video-render/performance`、`POST /video-render/performance`、`DELETE /video-render/performance/{id}` | 投放数据回流列表与汇总 / 录入更新 / 删除 |
| `GET /review/{token}`、`POST /review/{token}/feedback`、`GET /review/{token}/videos/{filename}` | 公开只读审片页接口（可选 `X-Review-Password` / `pwd`，限流且 no-store） |
| `GET /video-render/jobs/{job_id}/package` | 打包下载任务交付 ZIP（成片 / 源分镜 / SRT 字幕 / 清单 / 投放数据 / 审片意见） |
| `GET /video-render/jobs/{job_id}/storyboard` | 读取渲染任务的可编辑源分镜（`file` 可选；按审片意见修订用） |
| `GET /video-render/performance/insights` | 投放复盘洞察：成片 ROI 排名、平台/画幅分组与优化建议 |
| `GET /materials/status` | 素材分析状态：ffmpeg 可用性与上传限制 |
| `GET /materials` | 素材库列表（渲染成片 + 上传素材），支持 keyword/source/kind 筛选与汇总 |
| `POST /materials/upload` | 上传视频/图片素材并自动分析（视频 ≤200MB/180s，图片 ≤20MB） |
| `GET /materials/{material_id}`、`POST /materials/{material_id}/analyze` | 素材详情（含缓存分析）/ 执行或强制重算体检与分镜还原 |
| `DELETE /materials/{material_id}` | 删除上传素材（原文件/抽帧/缓存/渲染资产）；渲染成片只读不可删 |
| `POST /materials/{material_id}/storyboard/save` | 保存还原分镜或编辑后的分镜到 `config/video_render/storyboards/` |
| `GET /materials/{material_id}/file`、`GET /materials/{material_id}/frames/{name}` | 预览/下载素材原文件、缩略图/关键帧/镜头画面（thumb/k0..k5/s0..s11） |
| `POST /materials/{material_id}/ai-review` | AI 画面合规检测（`{platform?}`）：视觉模型抽检最多 6 张关键帧，返回风险等级/评分/问题清单/画面文字并重算上传准入（消耗视觉模型额度） |
| `POST /materials/{material_id}/ai-fix` | AI 自动修复（`{platform?, instruction?, issue_ids?}`）：确定性修正画幅/帧率/时长 + AI 改写分镜文案，写回分镜草稿并返回变更/提醒/最新准入判定；不改原始文件，需重新渲染生成新成片 |
| `POST /materials/{material_id}/ai-quality` | AI 内容质量评估：钩子/卖点/文案/视觉/节奏/CTA 六维打分 + 改进建议（消耗视觉模型额度） |
| `GET/PUT /video-render/performance/link` | 成片 ↔ 投放创意绑定查询/设置（经由素材库绑定表，与素材分析同源） |
| `POST /video-render/performance/fetch` | 按绑定创意 + 日期窗口从 ad_stat 聚合指标，自动回填工坊投放表单 |
| `POST /video-render/performance/parse-row` | 粘贴平台报表片段（CSV/TSV 含表头）解析为表单指标，多行自动求和 |
| `GET /materials/creatives/search` | 按标题检索投放创意（ad_creative），附带近 N 天消耗，供素材绑定 |
| `GET/PUT /materials/{material_id}/creative` | 查询素材详情携带 `creative_id` / 绑定·解绑投放创意（解绑传空） |
| `GET /materials/{material_id}/performance` | 素材关联创意的投放效果：当前 vs 上一等长周期环比 + 阈值异常 + 每日趋势 |
| `GET /materials/performance/overview` | 素材效果总览：在投创意效果榜（TOP/BOTTOM）+ 体检分 × ROI 四象限 |
| `GET /materials/performance/winning-patterns` | 高效素材共性提炼（类型/时长/镜头节奏），返回可直接注入 AI 生成分镜的一句话需求 |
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

导出统一走后端 `/export`：结果表格可选 Excel / CSV / JSON / Word / PDF。Excel 含“投放数据 + 分析结论”两个 sheet；Word/PDF 带问题、统计区间、结论与明细表；CSV 保持纯表格便于二次处理；JSON 保留元信息、数据说明、结论与按中文列名组织的明细行，便于程序处理；文本单元格已做公式注入转义。全站导出入口统一使用下拉菜单 `ExportDropdown`：结果表格提供 Excel / CSV / JSON / Word / PDF，操作审计提供 Excel / CSV / JSON，对话面板提供 Markdown / 纯文本 / JSON。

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
5. **资源约束**：自动补 `LIMIT`、查询超时、最大返回行数；导入限 10MB / 20 万行 / 64 列；附件解析限制表格 5 万行、PDF 200 页、Office(zip) 解压后 200MB。
6. **密钥隔离**：`.env` 与 `config/runtime_settings.json` 已加入 `.gitignore`；任务脚本子进程只注入只读库连接与 SQL 约束的最小环境变量，不传 LLM Key、写库密码、`AUTH_SECRET`。
7. **任务脚本通道**：脚本仅超级管理员可生成/启用（`/tasks/{id}/script`、`/tasks/{id}/mode=script` 返回 403），前端任务页的「脚本化/查看脚本/重新生成」入口对管理员与普通用户隐藏；执行侧三层防护——AST 白名单（禁 import/open/反射/`format`）、子进程最小环境 + 临时工作目录、运行时审计钩子（拦截文件读写、子进程、非数据库端口网络连接）。
8. **SSRF 防护**：模型 Base URL 禁止云元数据与 link-local；通知 webhook（设置页、任务级、`TASK_WEBHOOK_URL`）在保存与外发时校验，仅允许 http/https 且解析结果全部为公网地址，拒绝回环/内网/保留地址；外发请求禁用 3xx 重定向跟随（防公网地址跳转到内网/云元数据绕过校验）。
9. **匿名面收敛**：默认关闭 `/docs`、`/redoc`、`/openapi.json`（`DOCS_ENABLED=true` 才开启）；匿名 `/health` 只返回 `{status}`，完整健康详情（安全告警、数据日期、依赖状态）需登录或携带 `API_TOKEN`；`/prometheus/metrics` 默认需登录或 Bearer `API_TOKEN`（`METRICS_PUBLIC=true` 可显式放开）。
10. **限流**：敏感写接口（问数、上传、设置、任务、用户、技能、知识、数据导入等）按 `RATE_LIMIT_PER_MIN`（默认 30/分钟）；登录/验证码按 IP 独立的 `AUTH_LOGIN_RATE_PER_MIN`（默认 12/分钟）；其余写操作按 `WRITE_RATE_LIMIT_PER_MIN`（默认 240/分钟）。
11. **并发上限**：全局同时运行的 Agent 轮数上限 `AGENT_MAX_CONCURRENCY`（默认 8），超出立即返回 429，避免占满线程池与 LLM 并发费用失控。
12. **登录失败锁定**：同一账号连续失败 5 次锁定 5 分钟；之后每再失败一次，锁定时间额外叠加 10 分钟（`AUTH_MAX_LOGIN_FAIL` / `AUTH_LOCK_MINUTES` / `AUTH_LOCK_EXTRA_MINUTES`），登录成功清零。
13. **附件归属**：附件绑定上传者，只有上传者本人能在提问中引用；跨用户引用按「不存在或已过期」处理。
14. **日志收敛**：入口日志不再打印问句原文；`logs/trace-*.jsonl` 按 `LOG_RETENTION_DAYS`（默认 30 天）在启动时清理。
15. **前置反代**：`frontend/nginx.conf` 开启 realip 并透传 `X-Forwarded-Proto`，Caddy → nginx → 后端两跳后限流仍按真实客户端 IP 计数、Cookie `Secure` 标志正确。
16. **共享状态后端**：`REDIS_URL` 可选启用，限流、登录锁定、验证码、通知去重、Agent 并发槽位、流式会话（断线续传/跨 worker 取消/超时收口）全部跨进程生效；Redis 异常自动降级进程内实现，不阻断业务。并发槽位用有序集合 + 租约时间（`reply_timeout + 120s`），进程崩溃不会永久占坑；流式会话完成后按 15 分钟 TTL 自动清理。

## 错误处理

所有错误响应统一为三键包络 `{detail, code, request_id}`，**`detail` 与 `code` 都是面向用户的中文报错文案**（不再返回英文机器码）：

- **`detail`**：实际报错信息（人可读，前端直接展示；422 保持 FastAPI 字段数组格式）
- **`code`**：与 `detail` 同口径的中文报错信息——业务 `HTTPException` 原样沿用 detail（如「用户名或密码错误」「积分不足，请联系超级管理员分配积分」）；框架/代理的英文默认文案（如 `Not Found`）替换为中文状态提示（如「请求的资源不存在」），不会向前端展示代码
- **`request_id`**：追踪码，与 `X-Request-Id` 响应头一致——从错误定位到 trace 日志只需一个 ID

```bash
curl -s http://127.0.0.1:8000/nonexistent
# {"detail":"请求的资源不存在","code":"请求的资源不存在","request_id":"abc123def456"}
```

前端 `ApiError` 已读取 `code` 字段；401 统一按登录态失效处理（清本地令牌并广播跳转登录页），不再依赖英文 code 字符串。

## 建议的依据与可信度

报告里的「建议」不是模型自由发挥，链路是：规则先定问题 → 模型只写动作 → 代码回填依据并补验证/止损。

- **小样本闸门**：CTR 需曝光 ≥1000、CVR 需点击 ≥30、CPL 需线索 ≥3、ROI 需消耗 ≥300 才参与异常判定（`config/metrics.yaml` 里用 `min_sample_field` / `min_sample` 逐指标调整，设为 0 即关闭）。
- **漏斗定位**：每个异常带 `stage`（曝光→点击 / 点击→转化 / 转化→成交），建议先定位环节再给动作；动作点到哪个指标，就只挂该指标的异常依据，宁可用同对象的具体数值，也不拿别的指标顶替。
- **可验证收尾**：每条建议自动附「验证：跑满 3 天（累计曝光/点击/线索≥N）后看某指标是否回到阈值内；止损：连续 2 天仍越界就暂停或把预算降到一半」。
- **数据边界**：库里只有效果数据（消耗/曝光/点击/线索/转化/成交），计划配置只有 `ad_plan.budget`；出价、定向、素材画面不在数据内，回答会明说缺哪些维度，不编造。
- **建议采纳回填**：设置 → 回答反馈 里可给每条建议打标「可执行 / 太空泛 / 不适用」，并登记「已照做 / 没照做」和「变好 / 持平 / 变差」。这些标注直接决定回流：照做后变好的进 few-shot 正例，照做后变差或被标「太空泛」的进负例，页面顶部还会算「建议可执行率」作为质量指标。

## 账号与权限

登录采用「用户名 + 密码 + 图形验证码」，密码 scrypt 加盐存储，令牌为 HMAC 签名的无状态 token（改密/改角色/禁用后立即失效）。**登录态默认缓存 30 天（`AUTH_TOKEN_TTL_HOURS=720`），使用中每满 7 天自动滑动续期并顺延 30 天**，因此一周内继续使用无需重新登录，超过一个月完全未访问才会要求重新登录。密码策略只卡长度：**6~64 位，字符不限，纯数字也允许**。连续失败 5 次锁定 5 分钟，之后每再失败一次额外叠加 10 分钟。默认超级管理员 `admin / admin123456`，**使用默认/弱口令（`admin123456` / `admin` / `123456` / `password`）初始化或被超级管理员重置密码的账号会被标记 `must_change_password`（仅提醒，不强制）**：登录和所有接口照常可用，顶栏会显示「建议改密」提示，点击即可在「修改密码」弹窗自行更换；改密后标记清除（启动时也会扫描历史超管，仍在使用弱口令的自动打上提醒标记）。旧版本只有 `admin` 一种管理员，升级后首次启动会把旧 `admin` 自动迁移为 `super_admin`。

三种身份：

| 能力 | 超级管理员 | 管理员 | 普通用户 |
| --- | --- | --- | --- |
| 智能问数、数据看板 | ✅ | ✅ | ✅ |
| 定时任务 | ✅ 可看全部账号的任务 | ✅ 可看全部账号的任务 | ✅ 只看到并管理自己创建的任务 |
| 技能 | ✅ 可启停/删除/重载 | ✅ 可启停/删除/重载 | ✅ 只读（查看指引） |
| 技能、知识库、回答反馈、评估报告、回收站 | ✅ | ✅ | 仅技能只读；其余 ❌ |
| AI 模型配置、API Key、数据源连接、MCP、数据管理（含通知外发） | ✅ | ❌ | 仅「外观设置」 |
| 任务脚本通道（生成脚本 / 切换脚本执行） | ✅ | ❌ | ❌ |
| 全部会话 | ✅ | ✅ | ❌ |
| 用户管理（新建/改角色/禁用/删除/重置密码） | ✅ | ❌ | ❌ |
| 分配 / 扣回积分、查看任意用户积分流水 | ✅ | ❌ | 仅自己的流水 |
| AI 积分额度 | 不限额度、不拦截，但用量照常记账（余额可为负，仅用于统计） | 消耗个人积分，用完停用 AI | 消耗个人积分，用完停用 AI |

> 管理员定位为日常运营：知识库、技能、定时任务（智能模式）、回答反馈、全部会话查看；模型/API Key、数据库连接、MCP、任务脚本、通知 Webhook 等高敏感系统配置仅超级管理员可操作。超级管理员账号无需分配积分，超管尝试给自己或其它超管分配会被拒绝。

### 积分（AI token 额度）

- **换算口径**：1 积分 = 10,000 tokens，即 **100 万 token = 100 积分**；余额按 tokens 整数存储，界面按积分展示（保留两位小数）。
- **注册**：登录页支持切换「注册」，开放开关 `AUTH_REGISTER_ENABLED`（本地开发示例默认 true；`deploy/.env.example` 默认 false，正式部署建议关闭公开注册或常态设置邀请码）。注册即普通用户（`user`），赠送注册积分（`AUTH_REGISTER_BONUS_CREDITS`，默认 10 积分 = 100,000 tokens，设 0 不赠送或按体验额度调整），注册成功自动登录。防刷：`AUTH_REGISTER_INVITE_CODE` 非空时注册必须填写正确邀请码（登录页自动出现邀请码输入框）；`AUTH_REGISTER_DAILY_LIMIT_PER_IP`（默认 5，0 不限制）限制同一 IP 每日**成功注册**账号数，失败尝试不占名额；注册接口同时受登录限流桶约束。
- **计费权重**：每条模型配置可设 `credit_weight`（0.1~20，默认 1.0），结算时计费 tokens = 原始 tokens × 权重（例如高价/视觉模型设为 2，同样 10,000 tokens 实扣 20,000 额度）；前端模型卡片与编辑弹窗展示/可调；未记录模型名的旧 trace 按 1.0 计。
- **分配**：只有超级管理员能在「设置 → 用户与积分」给普通用户/管理员分配或扣回积分（可填备注、有快捷档位），并查看每个用户的积分流水；新建用户时也可直接给初始积分。超级管理员不限额度且用量照常记账，界面不再显示「分配积分」按钮，后端也会拒绝对超管分配/扣回。
- **超级管理员记账**：超管不预扣、不拦截，但每次 AI 调用仍写入扣费流水并累加已用积分，余额允许为负；顶栏积分弹层与用户管理页的「积分明细」可核对超管用量。单机模式（关闭登录）不记账。
- **消耗与拦截**：余额为 0（或不足一次最小调用）时 `/chat`、`/chat/stream`、`/report`、`/context/compact`、定时任务 AI 执行、图片上传视觉解析 `/files/parse` 一律拦截（接口返回 `402`，`detail` 与 `code` 均为中文提示），对话页输入框上方给出提示并禁用发送。
- **图片视觉解析计费**：`/files/parse` 上传图片时按视觉模型角色对应的模型 `credit_weight` 预估单轮预算并预扣，解析过程激活同一个 `llm_budget` 闸门（按指令文本 + 图片固定预估 tokens 截断 `max_tokens`，预算不足直接 402），完成后按网关实际 usage（缺失时按指令 + 图片预估 + 输出保守估算）结算并写入流水（`model` / `prompt_tokens` / `completion_tokens` / `weight` 齐全，`request_id` 以 `vision_` 开头与聊天请求隔离）；结算失败重试后写入待结算队列。低余额按余额截断仍可继续解析；TXT/CSV/PDF/Word 等纯本地解析不占用积分、不要求余额；前端上传成功后即时更新顶栏积分余额。
- **预扣与结算（单轮预算制）**：每轮 AI 开工前按「单轮预算基数 `CREDIT_TURN_RESERVE_TOKENS`（默认 20,000）× 思考倍率（fast 1 / auto 1.5 / deep 2）× 当前模型权重」估算本轮预算，原子预扣 `min(可用余额, 本轮预算)`，余额不足该预算时按余额截断仍可继续使用；预扣额同时作为本轮 LLM 预算闸门，每次调用按 prompt 估算 + 剩余预算截断 `max_tokens`，避免超过预扣额/余额白用；余额低于最小可用额度（200 计费 tokens）直接 402 提示余额不足。结束后按本轮实际 usage 加权后的 tokens 多退少补，普通账号余额封底到 0；同一 `request_id` 结算幂等；流程异常/取消/零用量自动释放预扣。流水与累计消耗只记**实际扣减**金额（余额不足时 note 标注实扣/未计 tokens），账实一致。
- **流水与月度统计**：扣费流水记录 `model`、`prompt_tokens`、`completion_tokens`、`weight`（加权平均），前端积分明细展示模型、输入/输出 tokens 与权重；`GET /auth/credits/summary?user_id=&month=YYYY-MM` 返回按模型拆分的月度用量汇总（超管可查全站/任意用户，普通用户仅自己），全站视角额外返回 `by_user`（消耗排行前 20）、`calls` 与每个模型的 `avg_weight`；`/auth/credits/me` 同步返回当月汇总与 `low_balance` 低余额标记（阈值 `CREDIT_LOW_BALANCE_THRESHOLD_CREDITS` 默认 2 积分），顶栏积分弹层展示本月已用与低余额提醒。超管可在「设置 → 月度积分报表」（`/settings/credits-report`）选择月份查看全站按模型拆分的调用次数、输入/输出 tokens、计费 tokens、消耗积分、平均权重、占比与用户消耗排行。
- **后台系统级 AI 调用计费**：`credits.bill_ai_usage` 统一结算不属于用户单轮主链路的模型调用（按实际 usage × 模型权重折算计费 tokens）：后台自动沉淀技能、后台自动学习行业知识、会话摘要压缩（同步/后台线程）、显式「生成技能」、超管模型连通性测试、定时任务脚本生成（含草稿兜底问数）；普通用户与管理员从余额扣减、余额不足时后台沉淀/摘要直接跳过不发起免费模型调用，超级管理员照常写入流水与累计用量；`request_id` 幂等（`sys_` 前缀），单机/未登录模式不记账；计费失败不打断主业务（重试后写入待结算队列）。
- **可靠扣费**：结算失败自动重试 3 次，仍失败写入 MySQL `app_credit_pending` 待结算队列（`request_id` 主键幂等、跨进程/容器共享，含模型与 token 明细），后续任一请求开工前自动补扣、幂等跳过已扣流水并释放残留预扣；数据库不可用时退回本地 `logs/credit_pending.jsonl` 应急，DB 恢复后自动迁回队列。数据库可用后的临时读写失败抛 `CreditStorageError`（接口 503「积分服务暂不可用，请稍后重试」），**生产环境默认禁止降级进程内存**（`CREDIT_MEMORY_FALLBACK=false`），只有测试或显式单机模式设 `true` 才走内存；历史已结算/已释放的 `app_credit_hold` 记录按 `CREDIT_HOLD_RETENTION_DAYS`（默认 7 天）机会式清理。
- **数据表**：余额 `app_user_credit`、流水 `app_credit_log`（类型 `register` / `grant` / `deduct`，记录操作人、备注、请求追踪码、模型/输入输出 tokens/权重）、预扣 `app_credit_hold`（`held` / `settled` / `released`）、待结算 `app_credit_pending`；已纳入 Alembic 迁移 `0003` + `0004`（`alembic upgrade head` 建表/补列，运行时 ensure 幂等兜底并兼容旧库自动补列）。
- **个人查询**：`GET /auth/credits/me`（本人余额 + 最近流水 + 当月汇总 + 低余额标记，顶栏「积分」胶囊弹层使用）；`GET /auth/credits/summary`（按模型月度汇总）；`GET /auth/credits/logs?user_id=`（超管可查任意/全部，普通用户只能看自己）；`POST /auth/users/{id}/credits`（超管分配/扣回，body `{credits, note}`，负数为扣回）。

隔离规则：会话（`chat_session.owner_id`）、长期记忆（`user_memory.user_id`）、通知、定时任务（`owner_id`）全部按账号归属；跨账号读写直接 404，不暴露存在性。管理员及以上在「设置 → 全部会话」可按账号筛选并只读查看所有人的对话。

**多用户边界（明确取舍）**：业务数据（`ad_plan` / `ad_creative` / `ad_stat` / `imp_` 导入表）、技能库、知识库、全局设置、LLM Key 与配额是**所有登录用户共享**的，没有按组织/数据集隔离。因此本系统定位是「可信内部成员共用的内部工具」，不要当作面向外部租户的 SaaS 使用；对外开放时请只给可信的人开账号，并给不同账号分别设密码。

**进程与状态边界**：
- **共享状态可外置到 Redis**：配置 `REDIS_URL` 后，限流计数、登录失败锁定、图形验证码、通知去重、Agent 全局并发槽位改存 Redis（未配置或不可用时自动回退进程内实现）。Web 与独立调度进程共享同一份状态，重启不再清零限流/锁定/并发计数。compose 内置 `redis` 服务并默认接好 `REDIS_URL=redis://redis:6379/0`。
- **独立调度进程**：`deploy/docker-compose.yml` 新增 `scheduler` 服务（`python scripts/run_scheduler.py`），Web 容器设 `SCHEDULER_IN_WEB=false` 不再启动调度与文件夹监听，Web 重启/升级不影响定时任务；本地直接 `uvicorn` 开发时 `SCHEDULER_IN_WEB` 默认 true 行为不变。两者用 MySQL `GET_LOCK("ad_agent_scheduler")` 互斥，即便同时启动也只有一个实例真正执行任务。
- **Web 可横向扩展到多 worker（Redis 模式下）**：配置 `REDIS_URL` 后，`/chat/stream` 的流式会话也落到 Redis（`ad:stream:{id}` 状态 Hash + `:events` 事件 List + `ad:streams:active` 运行集合 + 初始化互斥锁）：producer 线程仍固定跑在创建会话的 worker，任何 worker 都能消费/断线续传/取消；同进程消费端由本地 Condition 即时唤醒，跨 worker 消费端按 0.15 秒短轮询；创建者进程崩溃时，消费端在超过 `deadline + 3s` 后自动补发超时收口事件。多 worker 模式下会话上下文自动禁用进程内 L1 缓存（统一读 MySQL，避免跨 worker 串轮次），附件正文落盘 `config/attachments/` 跨 worker 共享。compose 中在 `deploy/.env` 设 `WEB_WORKERS=2` 即可以多 worker 运行；未配置 `REDIS_URL` 时仍自动回退进程内实现、保持单 worker。鉴权用户缓存同样落 Redis（`ad:auth:user:{id}`），账号变更时主动删除缓存键，禁用账号/改密跨 worker 立即生效。
- 定时任务的历史执行记录仍写 `config/scheduled_tasks.json`（与 Web 共享 `agent_config` 卷），单机串行写入由调度锁保证。这是当前架构的已知取舍。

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
    video_render.py 视频渲染技能引擎：分镜校验 / TTS口播 / 品牌包叠加与片尾 / 多尺寸 / 渲染 / 成片校验 / 批量任务
    video_studio.py 视频工坊引擎：平台规格预检 / 广告法合规 / 安全区 / 模板占位符与变量矩阵 / 素材库
    video_edit.py    自拍素材粗剪引擎：素材切点与画质分析 / 按脚本匹配镜头 / 素材起点·倍速·原声 / 品牌·配音·BGM 自动套用
    video_quality.py 视频质量检测引擎：渲染前 8 维质量评估（脚本/钩子/节奏/画面/声音/文案/转化/合规）与已渲染成片实测检测（结合素材分析）
    video_brand.py   品牌包预设引擎：Logo / 主色 / 水印 / 免责声明 / 片尾预设持久化与校验
    video_script.py  AI 分镜生成与改写引擎：商品简报 → 模型生成 → 清洗拟合 → 校验；自然语言规划 / AI 优化 / 合规修复 / 确定性禁用词替换
    video_auto.py    AI 一键成片编排：规划 → 生成 → 润色 → 自动套品牌包/配音/BGM → 合规修复预检 → 自动渲染（BGM 可读性校验与失败回退）
    video_review.py 审片与投放回流引擎：审片分享（密码/有效期/意见）/ 版本对比 / 投放指标计算 / 投放复盘洞察
    video_delivery.py 视频交付引擎：交付 ZIP（成片+源分镜+SRT+清单+投放/审片汇总）与修订源分镜读取
    material_analysis.py 素材分析引擎：素材库 / 体检评分 / 关键帧 / 镜头切分 / 分镜还原 / 上传准入判定（四平台规格与合规）
    material_ai.py   素材 AI 引擎：视觉模型关键帧合规审查 / 确定性规格修复 + AI 文案修复与草稿写回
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
  gen_seed_sql.py   生成部署种子 SQL（默认 1000 行）
  build_meta.py     口径入库
  run_eval.py       Golden Set 评估
  daily_report.py   日报生成与企业微信推送
  render_videos.py  投流视频批量渲染（分镜 JSON → 渲染 → 校验）
  etl_demo.py       staging 去重演示
deploy/
  docker-compose.yml
  Dockerfile
  mysql/init/01_schema.sql
  mysql/init/02_readonly_user.sh
  mysql/init/03_seed_demo.sql   部署自带 1000 条模拟数据（由 gen_seed_sql.py 生成）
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
