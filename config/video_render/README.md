# 视频渲染（投流视频批量生成）

分镜 JSON → 渲染 → 校验，对应技能 `视频渲染`（`app/skills/library/video_render/SKILL.md`）与模块 `app/core/video_render.py`。

## 目录约定

```
config/video_render/
├── storyboards/   # 分镜 JSON（每个 .json 一条分镜，或 {"storyboards": [...]} / 数组）；也是视频工坊模板库
├── assets/        # 图片 / 视频 / 音频素材（工坊素材库上传位置；分镜里的相对路径优先在这里找）
│   └── tts/       # 口播配音缓存 vo_<sha1>.wav（可随时删除，下一次渲染自动重建）
├── brands.json    # 品牌包预设（Logo / 主色 / 水印 / 免责声明 / 片尾；工坊保存，运行时 JSON）
├── performance.json  # 投放数据回流（运行时 JSON，不入库，可按任务+成片覆盖更新）
└── output/        # 渲染产物：output/<job_id>/<分镜名>.mp4 + manifest.json + *.render.json（不入库）
```

素材路径只能指向 `config/video_render/` 内的文件，`../` 越界会被分镜校验直接拒绝。

## 分镜 JSON 字段

| 字段 | 说明 | 默认值 |
| --- | --- | --- |
| `name` | 分镜名称，同时用作成片文件名 | `video` |
| `width` / `height` | 画幅（180~2160 的偶数） | 1080 / 1920 |
| `fps` | 帧率（15~60） | 30 |
| `bgm` | 全局背景音乐 `{path, volume}`，`volume` 0~1 | 无 |
| `tts` | 全局配音 `{voice, rate}`，`rate` -10~10 | 无（默认音色/0） |
| `brand` | 品牌包 `{preset_id, logo, logo_position, logo_scale, logo_opacity, watermark_text, watermark_opacity, brand_color, disclaimer, outro}`：Logo / 水印 / 主色字幕条 / 底部免责声明 / 自动追加品牌片尾 | 无 |
| `scenes[].duration` | 单镜时长（0.4~30 秒），总时长 ≤ 600 秒，最多 40 镜；口播更长时渲染前自动延长 | 必填 |
| `scenes[].image` / `video` / `color` | 背景三选一：图片 / 视频（循环铺满）/ 色值 | 必填其一 |
| `scenes[].title` | 主标题（居中偏上，最多 3 行；别名 `text`） | 空 |
| `scenes[].subtitle` | 底部字幕条（距底边 17% 画高，最多 2 行；别名 `caption`） | 空 |
| `scenes[].audio` | 本镜口播 / 音效（超出时长自动截断，不足自动补静音） | 空 |
| `scenes[].voiceover` | 口播文案（≤220 字）；与 `audio` 二选一，无 `audio` 时渲染前自动 TTS 合成并自动延长镜头 | 空 |
| `scenes[].voice` | 本镜单独指定音色（留空沿用 `tts.voice`/默认音色） | 空 |
| `scenes[].transition` | `none` / `fade`（开头淡入） | `none` |

示例见 `storyboards/demo_夏日新品投流.json`。

## 口播配音（TTS）

- 优先使用 OpenAI 兼容 `/audio/speech` 接口：环境变量 `VIDEO_TTS_API_BASE`（如 `https://api.openai.com/v1`）、`VIDEO_TTS_API_KEY`、`VIDEO_TTS_MODEL`（默认 `tts-1`）、`VIDEO_TTS_VOICE`（默认 `alloy`）；音色库内置 11 个标准在线音色（alloy/ash/ballad/coral/echo/fable/nova/onyx/sage/shimmer/verse），配置的自定义音色也会排在最前；
- 未配置时使用 Windows 本地 SAPI 音色库：自动优先 PowerShell 7 枚举中文基础音色（如 `Microsoft Huihui Desktop`、`Microsoft Kangkang`、`Microsoft Yaoyao`），每个基础音色扩展 5 种风格变体（标准 / 清亮 / 活泼 / 温柔 / 磁性），`voice` 字段可填基础音色名或 `基础音色@lively` 这类风格变体 id（变体由 ffmpeg 调整音高/语速并尽量保持原时长）；默认使用首个中文基础音色的标准变体；
- 合成结果按「引擎|音色|语速|文案」sha1 缓存到 `assets/tts/vo_*.wav`；带口播且未给 `audio` 的镜头会在渲染前自动合成，语音时长超过原镜时长时自动延长镜头（上限 30s）；
- 无可用 TTS 时渲染会明确失败并提示配置方式，不会静默生成无声成片。

## 品牌包、水印与品牌片尾

- 分镜全局 `brand` 字段（或视频工坊「启用品牌包」开关）统一控制整条成片：
  - `logo`：`assets/` 下图片文件名，`logo_position` 支持 `top-left / top-right / bottom-left / bottom-right`，`logo_scale` 0.04~0.3（画面宽度占比，默认 0.12），`logo_opacity` 0.1~1；
  - `brand_color`：`#RRGGBB` / `#RGB`，默认 `#2563EB`，用于字幕条底色与片尾背景；
  - `watermark_text`（≤40 字）+ `watermark_opacity`（0.05~0.6），绘制在 Logo 对角位置；`disclaimer`（≤120 字）固定在画面最底部、字幕安全区下方；
  - `outro`：`{title, subtitle, voiceover, duration}`，`duration` 1~8 秒（默认 2.5）；任意片尾文案非空时渲染前自动追加片尾镜头（`id=outro`、`generated_outro=true`、`transition=fade`、品牌主色背景），片尾 `voiceover` 自动走 TTS 合成并延长片尾；追加后超过 40 镜或总时长超过 600 秒会校验失败；
  - 源分镜（修订 / sidecar / 交付包）保留 `brand` 配置但不重复保存自动生成的片尾镜头，重新渲染时自动再追加。
- 品牌预设落盘 `brands.json`（最多 50 个）：`GET /video-render/brands` 列表、`POST /video-render/brands` 新增/更新（带 `id` 更新）、`DELETE /video-render/brands/{brand_id}` 删除；Logo 必须是素材库已有图片，保存时校验格式与范围。

## 工坊素材库与 AI 生成分镜

- 素材库可直接在视频工坊上传 / 搜索 / 复制文件名 / 删除，文件落到 `assets/`：
  - 图片 png/jpg/jpeg/webp/bmp ≤20MB；视频 mp4/mov/webm/mkv/m4v ≤120MB；音频 mp3/wav/m4a/aac/ogg/flac ≤30MB；
  - 上传时自动清洗文件名、同名追加 `_2/_3`；`GET /video-render/assets?kind=&keyword=` 列表与上限、`POST /video-render/assets`（multipart `file`）上传、`GET /video-render/assets/{filename}` 预览/下载、`DELETE /video-render/assets/{filename}` 删除；只允许单层文件名，拒绝路径穿越；删除素材不影响已渲染成片，但引用它的分镜 / 品牌包需要重新选择素材；
  - 分镜背景、品牌 Logo、BGM 下拉直接读取素材库列表，也可手动输入 `assets/` 下相对文件名。
- AI 生成分镜：`POST /video-render/storyboard/generate`（`{product, selling_points, audience?, brand_name?, platform?, aspect?, duration?, scene_count?, tone?, offer?, cta?, extra?}`）：
  - 使用当前配置模型按商品简报生成 3~8 镜分镜；`duration` 5~60 秒且满足 `1.5×镜数 ≤ duration ≤ 8×镜数`；自动清洗颜色、截断文案、拟合各镜时长使总和精确等于目标时长，生成后做结构校验与广告法高风险词扫描；返回 `storyboard` 与 `suggestions`，不自动入库，前端载入编辑器确认后再保存/渲染；
  - 返回的 `storyboard` 自带完整**拍摄脚本**：顶层 `script` 包含 `theme / goal / audience / selling_points / hook / cta / shooting_notes`；每个镜头包含 `shot_type`（景别）、`camera_move`（运镜）、`visual`（画面内容/怎么拍）、`action`（动作）、`material_hint`（实拍素材建议）。模型漏写时由 `_clean_storyboard` 依据简报与镜头文案补齐，保证可直接指导拍摄和剪辑；
  - 提示词模板：`app/prompts/video_storyboard.md`；逻辑模块：`app/core/video_script.py`；需要已配置可用模型，按 token 计入积分，未配置或模型异常返回明确中文 400 错误。

## 拍摄脚本、自拍素材粗剪与质量检测

公司真实场景通常是「先定脚本 → 用自拍素材剪 → 看质量好不好」，不再依赖纯色模板：

- **分镜剪辑字段**（schema v1 扩展，向后兼容）：
  - 每个视频背景镜头支持 `trim_start`（素材起点秒，0~600）、`speed`（倍速 0.5~2.0，默认 1.0）、`source_volume`（原声音量 0~1，默认 0）。渲染器会从 `trim_start` 开始截取、按 `speed` 变速并同步变速原声，再与镜内 `audio`/TTS 口播混音；无音轨素材会自动把 `source_volume` 归零并 warning；
  - 素材剩余长度不足镜头时长时校验给 warning「画面将循环播放」，质量检测也会扣分并提示换素材或调整起点/倍速；
  - `script` / `shot_type` / `camera_move` / `visual` / `action` / `material_hint` 会原样保存在源分镜、侧车与版本对比中，不参与渲染滤镜。
- **按脚本粗剪**：`POST /video-render/auto-edit`（body：`{storyboard, materials?[], platform?="douyin", transition?="fade", source_volume?, brand_id?="auto", voice?="auto", bgm?="auto", bgm_keyword?, tone?, auto_render?=false}`）：
  1. 不调用大模型、不扣积分；`materials` 省略时使用素材库全部视频（或分镜里已有的视频引用）；
  2. 逐条探测素材时长/分辨率/帧率/是否有音轨，用 ffmpeg scene 切点把每条素材拆成 0.9~5 秒的镜头窗口，并抽帧计算亮度/对比度/清晰度/饱和度质量分，过暗/模糊片段自动降低优先级；
  3. 按镜头时长与脚本的 `material_hint / visual / shot_type / title` 给窗口打分匹配，尽量不复用同一片段；镜头时长不足时自动降速（最低 0.5×）补齐，原声留空时有口播镜头自动静音、无口播且有音轨镜头保留 25% 环境声；
  4. 自动补齐缺失的拍摄脚本字段，按参数套用品牌包 / 自动选音色 / 自动选可用 BGM，跑结构校验、预检与 8 维质量评估；
  5. `auto_render=true` 时直接渲染并校验成片；返回 `{ok, storyboard, plan[], materials[], steps[], automation, preflight, quality, job, suggestions, error}`，`plan` 列出每镜使用的素材名、起点、结束点、倍速、有效时长、素材质量分与是否复用。
- **质量检测（好不好，不是只查能不能投）**：`POST /video-render/preflight` 的结果新增 `quality`，也可单独调 `POST /video-render/quality-check`：
  - 渲染前 `{storyboard | template, platform?}` 输出 8 维评分（权重）：脚本策略 12%、开头钩子 15%、剪辑节奏 14%、画面素材 15%、声音配音 14%、文案可读性 10%、转化引导 10%、合规与平台适配 10%；
  - 画面素材会真实读取图片/视频帧（带缓存）：检查亮度、对比度、清晰度、饱和度、分辨率、横竖屏裁切、素材覆盖是否循环、实拍占比；全纯色模板会被限制在 72 分以内并提示用自拍素材粗剪；
  - 节奏检查平均/最长/最短镜头、时长分布、总时长 8~35 秒、镜头数；钩子检查首镜时长 ≤3.5 秒与痛点/问句/数字钩子；声音检查口播覆盖率、语速（字/秒）、BGM 有无与音量、TTS 可用性与音频文件可读性；文案检查标题/字幕/口播长度与重复；转化检查 CTA、利益点、品牌露出、卖点覆盖；
  - 输出 `score / grade(A-D) / grade_label(优秀/良好/一般/待优化) / summary / dimensions[] / issues[](严重度+建议) / strengths[] / top_actions[] / metrics / benchmark`；合规命中或平台阻断时总分封顶 59 分；
  - 成片后 `{job_id, file?, platform?}` 复用素材分析引擎对已渲染成片抽帧、测镜头切换/音频电平/规格/时长，得到实测分，再按 65% 实测 + 35% 源分镜脚本评估合成总分，返回 `mode="rendered"`、`actual`、`storyboard_quality` 与合并后的维度/问题/优先改进。
- 前端入口：顶部「按脚本粗剪」弹窗（选择自拍素材、转场、原声、品牌包/音色/BGM、可勾选粗剪后自动渲染）；中间新增「拍摄脚本」面板（可编辑 7 项策划信息、一键复制 Markdown 脚本）；每个视频镜头新增「剪辑参数（素材起点/倍速/原声音量）」与「拍摄脚本执行（景别/运镜/素材建议/画面内容/动作）」；预检面板展示质量分与 8 维迷你进度条，可打开完整质量报告；渲染结果区新增「检测成片好不好」。

## AI 自动化：一句话一键成片 / AI 优化 / 合规修复

- **AI 一键成片**：`POST /video-render/auto-produce`（`{prompt?, product?, selling_points?, platform?="auto", brand_id?="auto", voice?="auto", polish?=true, auto_render?=true, ...}`）：
  1. 规划：`plan_brief` 把自然语言需求解析成结构化简报（提示词 `app/prompts/video_storyboard_plan.md`），自动推断商品/品牌/卖点/人群/平台/画幅/时长/镜数/风格/利益点/CTA/推荐音色与配乐关键词，非法值自动收敛；
  2. 生成分镜：复用 `generate_storyboard`；可选 `polish` 调 AI 润色（提示词 `app/prompts/video_storyboard_edit.md`，失败自动降级保留原分镜）；
  3. 品牌包：`brand_id="auto"` 自动套用最近更新的已保存预设，也可指定 id / `none`；Logo 素材缺失自动跳过 Logo，品牌配置校验失败自动跳过品牌包；
  4. 配音：按 `tone`/平台评分或 AI 推荐从 `tts_status().voices` 自动选音色写入 `tts.voice`；无可用 TTS 跳过；
  5. BGM：从素材库音频中优先选名称含 `bgm/music/配乐/伴奏/背景` 或推荐关键词的音频，音量 0.16，自动跳过口播类和无法被 ffmpeg 解码的损坏音频；渲染混音失败时自动去除 BGM 重试并清理失败任务目录；
  6. 合规与预检：先做确定性禁用词替换，再跑 `preflight_storyboard`；有阻断项时额外调用 AI 合规修复并再次预检；
  7. 渲染：`auto_render=true` 时直接 `render_single`；返回 `ok/brief/storyboard/steps/automation/preflight/job/suggestions/error`，每一步带 `done/skipped/failed` 状态与说明；
  - 逻辑模块：`app/core/video_auto.py`；规划 / 生成 / 润色 / 修复分别按实际模型用量计入积分；输入校验失败与模型生成失败返回 400，润色 / 品牌 / 语音 / BGM / 渲染失败尽量降级并在步骤中说明。
- **AI 优化与合规修复**：`POST /video-render/storyboard/optimize`（`{storyboard, instruction?, mode?: "optimize"|"fix"}`）：
  - 校验原分镜后只让模型改写标题/字幕/口播（可微调纯色镜头颜色与单镜时长），合并时严格保留原镜头数量、总时长（`_fit_durations` 精确对齐）、带图片/视频背景的镜头背景、品牌包、配音、BGM、画幅与 fps；
  - `fix` 模式与所有模式都会执行 `sanitize_storyboard_compliance` 确定性兜底替换（49 个高风险词映射表，替换结果不再包含任一禁用词），并覆盖分镜名、标题、字幕、口播、水印、免责声明、片尾标题/字幕/口播；
  - 返回 `{ok, storyboard, summary, changes, mode, compliance_before, compliance_after, compliance, model, usage}`。
- 前端入口：顶部「AI 一键成片」弹窗（一键成片 / 精细生成双页签、示例提示、平台/品牌包/音色下拉、AI 润色与自动渲染开关、步骤进度）；场景区「AI 优化文案」；预检面板「AI 一键修复」（完成后自动重新预检）。

## 投放预检与广告合规

`POST /video-render/preflight`（`{storyboard?, template?, asset_dir?, platform}`，平台默认 `douyin`）返回：

- 平台预设：`douyin`（抖音信息流/巨量引擎）、`qianchuan`（巨量千川）、`tencent`（腾讯广告/视频号）、`kuaishou`（快手磁力引擎）、`generic`（通用不限制），检查画幅、分辨率、时长、帧率、口播/BGM、TTS 可用性；
- 广告法高风险词库 49 个（绝对化 / 虚假承诺 / 诱导性），扫描分镜名、标题、字幕、口播，以及品牌水印、免责声明、片尾标题/字幕/口播，命中为阻断项（error）；
- 文字安全区：标题/字幕包围盒是否进入顶部状态区、底部文案组件区、右侧互动按钮区（warning）；
- 首镜钩子：首镜无文案或超过 5 秒给优化建议（warning）；
- 评分 `score = max(0, 100 - 20×error - 6×warning)` 为合规/平台分，`publishable = errors 为空`，结论三档：「可直接投放 / 基本可投，建议按提示优化 / 不建议直接投放：先修复阻断项」；返回体额外带 `quality`（8 维质量评分与优先改进建议，详见「拍摄脚本、自拍素材粗剪与质量检测」）。

## 批量生成方式

1. **视频工坊页面（`/video-studio`）**：左侧选择模板，中间可视化编辑分镜（拖拽排序/口播/BGM/画幅预设/手机预览、拍摄脚本与每镜景别/运镜/画面/动作/素材建议、视频剪辑参数），全局栏支持音色库分组下拉、BGM 素材下拉与品牌包（Logo/主色/水印/免责声明/片尾及口播，可保存/套用/删除品牌预设），镜头背景从素材库下拉选择；右侧选择投放平台做「投放预检与质量检测」并查看 8 维质量报告、勾选多尺寸渲染并下载，成片后可「检测成片好不好」；顶部提供「AI 一键成片」弹窗（一句话需求自动规划/生成/润色/套品牌包/配音/配乐/预检/渲染，另有精细生成页签）、「按脚本粗剪」弹窗（自拍素材自动选段剪辑）、「素材库」弹窗（分类上传/搜索/复制文件名/删除）与「模板批量生成」（CSV/Excel 粘贴表头与多行变量一次生成多版本）；场景区「AI 优化文案」与预检面板「AI 一键修复」帮你省去手工逐条改词。
2. **对话（技能路由）**：在对话里直接发分镜 JSON / 上传分镜 JSON 附件，说「渲染这个分镜」；或说「批量渲染全部分镜」渲染 `storyboards/` 下所有分镜，说「渲染 demo_夏日新品投流」渲染指定分镜。
3. **命令行**：
   ```bash
   .venv\Scripts\python.exe scripts\render_videos.py
   .venv\Scripts\python.exe scripts\render_videos.py --workers 2 --dir config\video_render\storyboards
   ```
4. **HTTP 接口**：
   - `GET /video-render/status`：ffmpeg / 字体 / TTS 状态、平台预设、画幅、目录、限制与用法
   - `GET /video-render/platforms`：投放平台预设与多尺寸画幅
   - `POST /video-render/storyboards/validate`：只校验分镜 JSON（含 voiceover/tts/brand 字段）
   - `POST /video-render/storyboard/generate`：AI 按商品简报生成分镜（需已配置模型，计入积分）
   - `POST /video-render/storyboard/optimize`：AI 优化分镜文案 / 一键合规修复（`mode=optimize|fix`）
   - `POST /video-render/auto-produce`：AI 一键成片（一句话需求 → 自动规划/生成/润色/品牌包/配音/BGM/合规预检/自动渲染）
   - `POST /video-render/auto-edit`：按拍摄脚本从公司自拍视频自动粗剪（切点分析、选段、素材起点/倍速/原声、品牌/音色/BGM、质量评估、可选自动渲染）
   - `POST /video-render/quality-check`：质量检测（分镜 8 维评估 / 已渲染成片实测检测 + 脚本综合评估）
   - `GET|POST /video-render/assets`、`GET|DELETE /video-render/assets/{filename}`：工坊素材库列表 / 上传 / 预览 / 删除
   - `GET|POST /video-render/brands`、`DELETE /video-render/brands/{brand_id}`：品牌包预设列表 / 保存（新增或更新）/ 删除
   - `POST /video-render/preflight`：投放预检（平台规格 / 安全区 / 极限词 / 首镜钩子 / 评分）
   - `GET /video-render/templates`、`GET /video-render/templates/{name}`：模板列表与原文
   - `POST /video-render/storyboards/save`：把分镜校验后保存为模板（`{storyboard, name?}`）
   - `POST /video-render/render`：单条渲染（`{storyboard, asset_dir?, aspects?}`，`aspects` 可选 `9:16 / 4:5 / 1:1 / 16:9`）
   - `POST /video-render/render-matrix`：模板占位符变量批量（`{template?, storyboard?, variables: [{...}], aspects?, asset_dir?}`，行数×画幅 ≤20）
   - `POST /video-render/batch`：批量渲染（`{storyboards: [...]}` 或 `{directory: "storyboards"}`）
   - `GET /video-render/jobs`、`GET /video-render/jobs/{job_id}`：任务列表与完整校验明细
   - `GET /video-render/jobs/{job_id}/videos/{文件名}`：下载成片
   - `POST /video-render/jobs/{job_id}/validate`：对已有成片重新校验
   - `POST /video-render/jobs/{job_id}/review-share`：生成审片链接（`{title?, note?, expires_days?=7, password?}`，1~30 天）
   - `GET /video-render/reviews`、`DELETE /video-render/reviews/{token}`：审片链接列表（带反馈/访问记录）与撤销
   - `GET /review/{token}`、`POST /review/{token}/feedback`、`GET /review/{token}/videos/{文件名}`：公开只读审片页数据 / 提交意见 / 播放成片（密码 header `X-Review-Password` 或 query `pwd`，限流且禁止缓存）
   - `GET /video-render/jobs/{base_job_id}/compare/{target_job_id}`：版本对比（成片参数、分镜文案/镜头差异、两版投放指标变化）
   - `GET|POST /video-render/performance`、`DELETE /video-render/performance/{id}`：投放数据回流（曝光/点击/转化/消耗/成交金额 → CTR/CVR/CPC/CPA/ROI/CPM）
   - `GET /video-render/performance/insights`：投放复盘洞察（ROI 排名、最佳/待优化、平台/画幅分组、中文建议）
   - `GET /video-render/jobs/{job_id}/package`：打包下载交付 ZIP（成片 / 源分镜 / SRT 字幕 / 清单 / manifest / 投放数据.csv / 审片意见.md；临时文件响应后删除）
   - `GET /video-render/jobs/{job_id}/storyboard?file=`：读取渲染任务的可编辑源分镜（修订用）

## 审片分享、版本对比与投放回流

- 审片分享：把渲染任务固化为只读快照（落盘 `config/video_reviews.json`），支持 1~30 天有效期与可选访问密码（token 作盐 scrypt 哈希），评审人在 `/review/{token}` 看成片/分镜/校验项并提交「通过 / 需修改 / 评论」；创建人可看访问次数与意见并撤销。
- 版本对比：对比两个渲染任务的成片参数与分镜文本/镜头增删/口播/TTS 变化，并附带两版投放指标差异（两版同成片均录入投放数据时）。
- 投放回流：按「渲染任务 + 成片文件」录入曝光、点击、转化、消耗、成交金额（重复保存覆盖更新），自动计算 CTR / CVR / CPC / CPA / ROI / CPM；数据落盘 `performance.json`。
- 交付包：`GET /video-render/jobs/{job_id}/package` 按任务动态打包 ZIP（不落持久文件），含成片、可再次编辑渲染的源分镜 JSON、按镜头时长生成的 SRT 字幕、`清单.md`、脱敏 `manifest.json`；有投放记录/审片链接时自动附 `投放数据.csv`（UTF-8 BOM）与 `审片意见.md`。
- 投放复盘：`/video-render/performance/insights` 按 ROI 对成片排序，识别画幅/模板并汇总平台与画幅表现，生成带等级的复盘建议；视频工坊「投放复盘」页签可查看并复制 Markdown 报告。
- 按意见修订：审片卡片「按意见修订」通过 `/video-render/jobs/{job_id}/storyboard` 读取 sidecar `source` 源分镜载入编辑器，并展示最新评审意见；旧任务缺少 source 时降级为占位纯色分镜并提示。
- 视频工坊顶部「审片与版本」弹窗整合四个页签（版本对比 / 审片分享 / 投放数据 / 投放复盘），结果区支持「打包下载」；公开审片页组件为 `frontend/src/views/ReviewView.vue`，后端引擎 `app/core/video_review.py` 与 `app/core/video_delivery.py`。

## 模板占位符

任意文本字段（`name`、`title`、`subtitle`、`voiceover`、`bgm.path` 等）都可写 `{{字段名}}`，如 `{{标题}}`、`{{卖点}}`、`{{价格}}`。批量时每行变量是一个对象，必须包含模板里出现的全部占位符字段，缺字段直接返回 400 并列出缺失字段；多行时成品名自动追加 `_01/_02`，多尺寸再追加 `_9x16/_4x5/_1x1/_16x9`。

## 成片校验项

文件存在且非空 → 格式探针（时长 / 分辨率 / 帧率 / 视频编码 / 像素格式 / 音轨）→ 时长误差 → 分辨率一致 → 帧率一致 → `h264` + `yuv420p` → `aac` 音轨 → 完整解码无报错 → 抽帧黑屏 / 纯色检查 → 配置了音频时的音量检查（不允许静音）。

任一 error 级检查未通过，该条分镜标记为失败并在报告 / manifest 中给出原因；warning 不阻断（例如全部分镜都没有文案、未设置音频）。

## 素材分析：上传准入判定与 AI 合规修复

素材分析页（`/materials`）除体检评分与分镜还原外，会对每条视频按四个投放平台（抖音信息流 / 巨量千川 / 腾讯广告 / 快手磁力引擎）分别给出「能不能上传」的结论：

- **判定口径**：视频校验错误、画幅非 9:16、最短边 < 480px、时长低于平台下限或超过上限、体积超平台上限、分镜文案命中广告法高风险词（渲染成片优先扫描渲染当时的源分镜 `source_storyboard`）以及 AI 视觉审查的高/中风险问题为阻断项；分辨率低于推荐、时长不在 6~30s、体积 > 80% 上限、fps < 24、非 MP4/MOV、非 H.264+yuv420p、音轨非 AAC、无音轨/静音、尚未做 AI 画面合规检测为建议优化项。每项带 `code / category / title / detail / advice / fix_type`（`ai_fix` / `ai_fix_rerender` / `ai_review` / `manual`）。
- **脚本合规扫描**：复用 `video_studio.scan_compliance` 扫描分镜名称、标题、字幕、口播与品牌水印/免责声明/片尾文案；原始上传视频没有可扫描文案时提示运行 AI 视觉合规检测。
- **AI 画面合规检测** `POST /materials/{id}/ai-review`（body `{platform?}`）：调用视觉模型抽检最多 6 张关键帧（`k0..k5`），识别画面内嵌文字中的广告法极限词、虚假承诺、站外引流/二维码/联系方式、违禁内容、侵权/观感风险；归一化结果写入 `analysis.ai_compliance` 并重算上传准入，消耗视觉模型额度（按模型权重计费，备注「AI 视频合规审查」）。
- **AI 自动修复** `POST /materials/{id}/ai-fix`（body `{platform?, instruction?, issue_ids?}`）：先确定性修正画幅/帧率/时长（不调用模型），存在可改写项或用户指令时调用 `video_script.optimize_storyboard(mode="fix")` 改写文案，再确定性清理高风险词并校验分镜；结果写回分析缓存里的分镜草稿，并在对应问题项标记 `fixed_in_draft=true`、平台检查 `draft_fixed=true`、顶层 `pending_rerender=true`。**修改草稿不会改变磁盘上的原视频**，因此原素材准入仍显示阻断，页面以「已在草稿修改 · 待重新渲染」标签替代修改按钮，用户点击「用此分镜渲染」生成新成片并重新分析后即可通过准入；`issue_ids` 传入时只处理选中的 AI 问题。
- **分析缓存**：`ANALYSIS_VERSION=2`，旧缓存自动失效；列表项透出 `upload_status / upload_label / upload_can_upload / upload_summary` 供卡片显示上传状态徽标。
- 引擎拆分为 `app/core/material_analysis.py`（准入判定与合规扫描）与 `app/core/material_ai.py`（视觉审查、修复与草稿写回），前端页面 `frontend/src/views/MaterialsView.vue`、接口类型 `frontend/src/api/materials.ts`。

## 相关页面与模块

- 视频工坊页面：`frontend/src/views/VideoStudioView.vue`（`/video-studio`）
- 预检/合规/模板/矩阵/素材库引擎：`app/core/video_studio.py`
- 品牌包预设：`app/core/video_brand.py`（落盘 `brands.json`）
- AI 生成 / 优化 / 合规修复：`app/core/video_script.py` + `app/prompts/video_storyboard.md`、`video_storyboard_plan.md`、`video_storyboard_edit.md`
- AI 一键成片编排：`app/core/video_auto.py`
- 自拍素材粗剪：`app/core/video_edit.py`
- 视频质量检测：`app/core/video_quality.py`
- 渲染、品牌包叠加与 TTS 引擎：`app/core/video_render.py`
- 素材分析页：`/materials`（可把还原出的分镜保存后一键跳转视频工坊；支持四平台上传准入判定、AI 画面合规检测与逐条/一键 AI 修复后重新渲染）
- 素材分析引擎：`app/core/material_analysis.py`（准入判定/合规扫描）与 `app/core/material_ai.py`（视觉审查 / 确定性规格修复 + AI 文案修复）