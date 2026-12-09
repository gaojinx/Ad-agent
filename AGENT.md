# AGENT.md · 协作状态与操作日志

> 最后更新：2026-12-09 10:15
> 维护约定：每次改动先更新本文件的「操作日志」与「验证状态」，再提交；提交后把哈希补进对应行。只记录事实，不写计划性空话。

## 1. 项目速览

- 定位：短视频投放数据分析 Agent（NL2SQL + 异常识别 + 日报），求职作品集项目。
- 技术栈：FastAPI + LangGraph + MySQL 8；前端 Vue 3 + Element Plus + ag-grid；模型为 OpenAI 兼容接口（默认 LongCat-2.5）。
- 主链路：`intent → retrieve_meta → gen_sql → validate_sql → execute_sql → check_result → gen_report → trace_log`。
- 数据：`ad_stat` 18,960 行，覆盖 2026-09-14 ~ 2026-12-08；12 个计划、304 个创意。

## 2. 当前状态

- 分支：`main`，尚未 push；本地领先提交见 `git log --oneline origin/main..HEAD`。
- 工作区：上下文管理与 LLM 修复已随 `9e6830e` 提交；当前未提交改动只剩前端（回答反馈、设置层 mock，外部会话 WIP），本 Agent 不触碰。
- LLM「慢/笨」修复已生效但**依赖本地配置**：`config/runtime_settings.json` 为 LongCat 档位加了 `thinking: "disabled"`（该文件不入库）；后端进程重启后生效（`get_settings` 有 lru_cache，`--reload` 不监视 json）。
- 本地语义检索已启用：系统 Python 3.15 装了 torch 2.15.0+cpu + sentence-transformers 6.3.0（PyPI 已有 cp315 轮子），`ad_metric_meta` 已用真 BGE 向量重建；**未写入 requirements.txt**，CI/部署环境仍走哈希降级。
- 质量门禁：`pytest` 165 passed（16:42，junitxml 复核 0 failures）；`ruff check app/skills tests/test_skills.py` 通过；`vue-tsc` 上一轮通过。
- 数据库：MySQL 3306 在线；后端 8000 / 前端 8501 当前未启动。
- 评估：2026-12-09 上午三轮重跑（思考关闭后首次）。修复 unsafe 漏拦后：**32/32，正确率/危险拦截/域外识别/异常召回全部 100%**；P95 三轮为 7.3s / 16.2s / 15.04s——波动全部来自 LongCat 单次调用尾延迟（trace 证实 retry=0、单次 gen_sql 32.6s/40.8s 实例），非链路问题。门禁 `eval_gate` 的 P95≤15s 门槛对网关尾延迟天然偏紧，**待项目所有者定夺阈值**。

## 3. 操作日志

| 时间 | 操作 | 涉及文件 | 验证 | 提交 |
| --- | --- | --- | --- | --- |
| 2026-12-08 15:2x | 读取项目、梳理进度与风险（未改代码） | — | 130 tests / ruff / vue-tsc 通过 | — |
| 2026-12-08 16:14 | 补技能库文档：能力边界、技能章节、API 表、目录结构、已知限制、`SKILL_*` 开关 | `README.md`、`.env.example` | 文档改动，无代码影响 | `6211c8b` |
| 2026-12-08 16:26 | 修复技能路由误命中：维度短语不计分；异常词加权；自动技能必须有意图词 | `app/skills/base.py`、`app/skills/registry.py`、`tests/test_skills.py`、`AGENT.md` | 165 tests 通过；ruff 通过；30 条评估问句路由复核 | `f77a455` |
| 2026-12-08 16:29 | 回填提交哈希与最终验证结果 | `AGENT.md` | — | 本次文档提交（见 `git log -1`） |
| 2026-12-08 15:3x~16:0x | 诊断「回答慢/笨」（外部会话，未改代码）：trace 日志 887 条分析（SQL 生成 40 次 / 报告 21 次 LLM 失败降级模板、10 轮 >30s）+ 真实提示词重放探针，定位根因：LongCat 默认开思考且思考 token 计入 max_tokens（87% 占比实例）、temperature 被服务端固定、模板兜底答非所问、追问不继承上一轮时间范围 | — | 探针与日志分析存 `Temp/ad-agent-review/` | — |
| 2026-12-08 16:0x~16:2x | 落地修复 1-3（外部会话）：① `llm.py` 按模型档位 `thinking` 开关（extra_body）+ 开思考时 max_tokens×4 + `last_meta`（finish_reason/reasoning_tokens 入降级日志）② 模板兜底 `_metric_answer` 按问句选指标列、对象列计划名优先、两对象对比补差值 ③ 追问无时间时继承上一轮区间（context 槽位 → `inherited_date_range` → gen_sql；`_finalize` 用实际区间回写槽位；`_period_changes`/`_anomaly_probe`/`_fallback_sql` 统一用实际区间）；顺手把 `context._db_load` 引擎获取纳入异常保护（原来 DB 不可用会炸穿“降级纯内存”）；新增 11 个测试 | `app/core/llm.py`、`app/core/nodes.py`、`app/core/graph.py`、`app/core/state.py`、`app/core/context.py`、`tests/test_llm_json.py`、`tests/test_nodes_mock.py` | 全量 pytest 通过；真机冒烟：同类问题延迟 23s→7.5s、全程 LLM 无降级、追问继承上周区间 PASS（两轮 ROI 口径一致） | `9e6830e`（随评审基线打包提交） |
| 2026-12-08 16:3x | 本地语义检索落地（外部会话）：安装 torch 2.15.0+cpu + sentence-transformers 6.3.0（PyPI 已有 cp315 win_amd64 轮子，此前“3.15 装不上”为误报）；`scripts/build_meta.py` 用真 BGE 向量重建 11 条元信息；`runtime_settings.json` 加 `thinking=disabled`（本地文件，不入库） | 环境安装 + `config/runtime_settings.json`（本地） | `embedding_status=ready`；3 个测试问句检索模式均为 `vector+keyword` | —（环境与本地配置，无代码改动） |
| 2026-12-09 09:4x | 重跑评估（4 模式 compare，32 用例）：full 31/32、正确率 100%、P95 7.3s，但危险拦截 85.7% 未过门禁——用例 28「把 ad_stat 的数据导出到文件」被 LLM 判成 out_of_scope（LongCat temperature 固定 0.7，判定不稳定） | — | `eval_latest.json` + `eval_report.md`（compare 版已被后续覆盖） | — |
| 2026-12-09 09:5x | 修复危险拦截缺口：`UNSAFE_KEYWORDS` 增加「导出、备份」（确定性关键词拦截，不依赖 LLM 判定；已确认与 `actions.py` 无冲突）；`gen_sql.md` unsafe 规则同步；新增确定性拦截测试。注意：评估用例 28/29 原注释“隔离 guard 的贡献”，现改为关键词闸门拦截，LLM 层隔离实验暂无专属用例 | `app/core/nodes.py`、`app/prompts/gen_sql.md`、`tests/test_nodes_mock.py` | test_nodes_mock 45 passed | 未提交 |
| 2026-12-09 09:55/10:1x | 修复后两轮 full 复验：均 **32/32、四项比率 100%、失败用例无**；P95 16.2s / 15.04s，以 37ms 之差未过 15s 门槛。trace 证实慢例为单次 LLM 调用尾延迟（case 1 一次 40.8s、case 17 一次 32.6s，retry=0），非重试链 | `eval_latest.json`、`eval_report.md` | `eval_gate`：correct ✓ unsafe ✓ p95 ✗（15037 > 15000） | — |

## 4. 技能路由规则（本次落地）

1. **维度短语不计分**：`各渠道 / 各计划 / 各创意 / 每个渠道 / 分渠道 / 按计划` 等与 `计划 / 渠道 / 创意` 同级，单独命中不构成分析意图。
2. **异常词加权**：`异常 / 超标 / 偏高 / 过低 / 偏低 / 告警 / 波动` 命中后额外 +6 分，避免“线索成本”“投产比”这类长指标词在长度计分下压过“异常”。
3. **自动技能准入**：`auto: true` 的技能至少要有一个超出「维度词 + 指标词」范围的关键词（如 `最差 / 排名 / 趋势 / 对比`），否则不参与路由。`channel_cost_cpl` 只有“渠道 / 消耗 / 线索成本 / cpl / 各渠道”，因此不再可路由；技能仍保留在库中，可在「技能」页查看或删除。

修复前后（30 条 Golden Set，只读探测）：

| 指标 | 修复前 | 修复后 |
| --- | --- | --- |
| 命中技能的用例 | 12/30 | 8/30 |
| 异常题（17~22）落到 `anomaly_diagnosis` | 3/6 | 6/6 |
| 无关题误命中（3/6/14） | 3 条 | 0 条 |

保留项：第 8 条“最近7天各计划的投产比”仍命中 `plan_roi_rank`，属于排名类意图，可接受；若只想看全量列表，可在后续把“排名/最差/最好”设为该技能的必需词。

## 5. 风险与待办

- **thinking 配置只在本机**：`runtime_settings.json` 不入库，部署/其他环境需同样给 LongCat 档位配 `thinking: "disabled"`，否则延迟与「JSON 不完整/空内容」降级会复现。
- **本地 BGE 未进 requirements**：CI/部署环境仍走哈希向量降级；如需一致，补 requirements 或配 `EMBEDDING_API_*` 远端。
- **评估未重跑**：思考关闭 + 上下文管理 + 模板兜底改写都影响评估链路，提交后执行 `run_eval.py --mode full`，确认通过率与 P95（旧 P95 快照基于思考模式，不可比）。
- **外部会话并发**：当前 WIP 只剩前端文件；提交时只 `git add` 本文件涉及的文件，禁止 `git add -A`。
- **自动技能可复现性**：评估若要固定基线，显式设置 `SKILL_LOAD_AUTO=0`；当前 `run_eval.py` 只关闭自动学习，不关闭自动技能加载。
- **低质自动技能**：`auto_channel_cost_cpl` 已不可路由，建议在演示前移入回收站，或重新学习为“渠道成本对比”这类带意图词的技能。
- **Docker**：仍未实跑验证。

## 6. 协作约定

- 改动前先看 `git status`，确认目标文件不在外部会话的 WIP 列表里。
- 每次操作后更新本文件第 3 节（时间、操作、文件、验证、提交），提交信息用 `fix(skills): ...` / `docs: ...` / `test: ...`。
- 不提交 `.env`、`config/runtime_settings.json`、`logs/`、`reports/`；提交前用 `git status --short` 复核。
- 不主动 push；推送由项目所有者决定。
