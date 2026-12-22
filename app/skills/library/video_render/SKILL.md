---
name: video_render
title: 视频渲染
description: 分镜 JSON → 渲染 → 校验，批量生成投流短视频（支持拍摄脚本、公司自拍素材自动粗剪、素材起点/倍速/原声剪辑、8 维视频质量检测与成片实测、口播配音、AI 生成分镜、AI 一键成片自动化、AI 优化与合规修复、素材分析/四平台上传准入判定/AI 画面合规检测/一键 AI 修复并重新渲染、工坊素材库、品牌包 Logo/主色/水印/免责声明/片尾、平台合规预检、模板占位符变量批量、多尺寸套件、审片分享、版本对比、投放数据回流、交付包 ZIP、投放复盘与按审片意见修订）
keywords: [视频渲染, 渲染视频, 渲染成片, 渲染分镜, 分镜, 分镜json, 分镜 JSON, 投流视频, 视频成片, 批量生成视频, 批量渲染, 渲染, 出片, 视频工坊, 拍摄脚本, 分镜脚本, 自拍素材, 实拍素材, 粗剪, 按脚本粗剪, 视频剪辑, 素材起点, 倍速, 质量检测, 视频好不好, 质量评分, 成片检测, 口播配音, AI 生成分镜, AI 一键成片, 一键成片, AI 优化分镜, AI 合规修复, 一句话成片, 写分镜, 素材库, 素材分析, 上传准入, 能不能上传, 视频合规, 合规检测, AI 修改, 修复视频, 品牌包, 品牌 Logo, 水印, 免责声明, 片尾, 投放预检, 多尺寸, 审片, 视觉审片, 版本对比, 投放回流, 交付包, 打包下载, 投放复盘, 按意见修订]
priority: 8
---

本技能把**分镜 JSON** 渲染成可投流的 MP4，并自动完成成片校验，支持单条与批量。

## 输入：分镜 JSON（schema v1）

```json
{
  "name": "夏日新品_投流A",
  "width": 1080,
  "height": 1920,
  "fps": 30,
  "bgm": {"path": "bgm.mp3", "volume": 0.25},
  "tts": {"voice": "Microsoft Huihui Desktop", "rate": 0},
  "scenes": [
    {
      "duration": 3,
      "color": "#101828",
      "title": "夏天出油到反光？",
      "subtitle": "3 秒看懂油皮救星",
      "voiceover": "夏天出油到反光？三秒看懂油皮救星。",
      "audio": "vo_hook.mp3",
      "transition": "fade"
    }
  ]
}
```

- 全局：`name`、`width`/`height`（180~2160 且为偶数，默认 1080×1920）、`fps`（15~60，默认 30）、`bgm`（可选，`path` + `volume` 0~1）、`tts`（可选，`voice` 音色名 + `rate` 语速 -10~10，默认 0）、`brand`（可选，品牌包，见下文）。
- 每个分镜 `scenes[i]`：
  - `duration` 必填，0.4~30 秒；总时长不超过 600 秒，最多 40 镜；
  - 背景三选一：`image`（图片路径）/ `video`（视频路径，自动循环铺满时长）/ `color`（#RRGGBB 或 #RGB）；
  - 可选 `title`（画面主标题，居中偏上，最多 3 行）、`subtitle`（底部字幕条，最多 2 行）、`audio`（口播/音效）、`voiceover`（口播文案，≤220 字；配置后渲染前自动合成 TTS 音频，镜头时长不够会自动延长，若同时给了 `audio` 则优先用 `audio`）、`voice`（本镜单独指定音色，留空沿用全局 `tts.voice`/默认音色）、`transition`（`none` / `fade`）；
  - 兼容别名：`text` → `title`，`caption` → `subtitle`。
- 模板占位符：任意文本字段可写 `{{字段}}`（如 `{{卖点}}`、`{{价格}}`），配合变量表逐行替换；缺字段会直接报错，不会生成带占位符的成片。
- 素材路径：相对分镜文件同目录或 `config/video_render/assets/`；**只允许引用 `config/video_render/` 内的文件**，越界路径直接判校验失败。
- 素材格式：图片 png/jpg/jpeg/webp/bmp；视频 mp4/mov/webm/mkv/m4v；音频 mp3/wav/m4a/aac/ogg/flac。

## TTS 配音（口播）

- 优先走 OpenAI 兼容语音接口：环境变量 `VIDEO_TTS_API_BASE`（如 `https://api.openai.com/v1`）、`VIDEO_TTS_API_KEY`、`VIDEO_TTS_MODEL`（默认 `tts-1`）、`VIDEO_TTS_VOICE`（默认 `alloy`）；`/video-render/status` 返回 `voices` 音色库（含 `id / label / style / desc / base_voice / variant / group_label`），内置 `alloy/ash/ballad/coral/echo/fable/nova/onyx/sage/shimmer/verse` 等 11 个标准音色并优先展示配置的 `VIDEO_TTS_VOICE`；
- 未配置时使用 Windows 本地 SAPI 音色库：优先通过 `pwsh`（PowerShell 7）枚举并合成桌面 + OneCore 中文基础音色（如慧慧、康康、瑶瑶），每个基础音色自动扩展 5 种风格变体（标准 / 清亮 / 活泼 / 温柔 / 磁性），`tts.voice` 与 `scenes[].voice` 可填基础音色名（如 `Microsoft Huihui Desktop`）或风格变体 id（如 `Microsoft Huihui Desktop@lively` / `Microsoft Kangkang@steady`）；风格变体由 ffmpeg 做音高与语速调整并保持接近原语音时长；若只枚举到非中文音色会自动回退使用全部可用音色；指定不存在的音色会返回明确中文错误，不再静默回退默认音色；
- 口播音频按「引擎|音色|语速|文案」sha1 缓存到 `config/video_render/assets/tts/vo_*.wav`，重复文案不重复合成；
- 口播语音时长 + 0.25s 超过镜头原时长时，自动把该镜延长到语音时长 + 0.35s（上限 30s），并重算总时长。

## 品牌包、水印与品牌片尾

分镜 JSON 可带全局 `brand` 对象，整条成片统一生效：

```json
{
  "brand": {
    "preset_id": "br_xxxxxxxx",
    "logo": "logo.png",
    "logo_position": "top-left",
    "logo_scale": 0.12,
    "logo_opacity": 1.0,
    "watermark_text": "官方旗舰店",
    "watermark_opacity": 0.22,
    "brand_color": "#2563EB",
    "disclaimer": "效果因人而异，具体以实际使用为准",
    "outro": {"title": "关注领券", "subtitle": "点击左下角看详情", "voiceover": "现在下单，点击左下角领券。", "duration": 2.5}
  }
}
```

- `logo`：素材库图片文件名（仅允许 `config/video_render/` 内图片），自动按宽度占比等比缩放；`logo_position` 可选 `top-left / top-right / bottom-left / bottom-right`；`logo_scale` 0.04~0.3（占画面宽度比例），`logo_opacity` 0.1~1；
- `brand_color`：`#RRGGBB` / `#RGB`，用于字幕条底色与片尾背景；
- `watermark_text`：≤40 字，绘制在 Logo 对角位置（无 Logo 时右上角），`watermark_opacity` 0.05~0.6；
- `disclaimer`：≤120 字，固定在画面最底部（位于字幕安全区下方，不占字幕位置），最多 2 行；
- `outro`：片尾标题 / 字幕 / 口播（可选，四者任一有内容时自动在末尾追加 1 镜 `id=outro`、`generated_outro=true` 的片尾镜头，背景为品牌主色，`transition=fade`，`duration` 1~8 秒；片尾口播自动合成配音并延长片尾）；片尾不占原 40 镜额度里的源分镜，但追加后超过 40 镜或总时长超 600 秒会校验失败；
- 品牌预设：`GET /video-render/brands`、`POST /video-render/brands`（新增/更新，body 为品牌字段 + `name` + 可选 `id`）、`DELETE /video-render/brands/{brand_id}`，落盘 `config/video_render/brands.json`（最多 50 个预设）；
- 预览 / 版本对比 / 交付包中品牌 Logo 只暴露 `has_logo`，不泄露本地路径；`_source_storyboard` 生成的源分镜会保留品牌配置但不重复保存自动追加的片尾镜头，重新渲染时自动再生成片尾。

## 工坊素材库与 AI 生成分镜

- **素材库**：上传到 `config/video_render/assets/`，供分镜背景、Logo、BGM 直接按文件名引用：
  - `GET /video-render/assets?kind=all|image|video|audio&keyword=` 返回 `items`、各类型 `counts` 与体积上限 `limits`；
  - `POST /video-render/assets`（multipart `file`）自动清洗文件名、同名追加 `_2/_3`，校验格式与体积：图片≤20MB（png/jpg/jpeg/webp/bmp）、视频≤120MB（mp4/mov/webm/mkv/m4v）、音频≤30MB（mp3/wav/m4a/aac/ogg/flac）；
  - `GET /video-render/assets/{filename}` 鉴权读取 / 预览素材；`DELETE /video-render/assets/{filename}` 删除（不影响已渲染成片）；不允许路径穿越，仅允许直接位于 `assets/` 下的单层文件名。
- **AI 生成分镜**：`POST /video-render/storyboard/generate`（body：`{product, selling_points, audience?, brand_name?, platform?, aspect?, duration?, scene_count?, tone?, offer?, cta?, extra?}`）：
  - 按当前配置模型生成 3~8 镜、可编辑可渲染的分镜 JSON；`duration` 5~60 秒且需满足 `1.5×镜数 ≤ duration ≤ 8×镜数`；模型输出后自动清洗颜色 / 截断文案 / 把各镜时长按比例拟合并四舍五入到 0.1 秒，保证总分镜时长严格等于目标时长；生成后自动跑结构校验并扫描广告法高风险词，返回 `{ok, storyboard, scene_count, total_duration, aspect, platform, tone, compliance, suggestions, model, usage}`；
  - 需已配置可用模型；按实际 token 计入用户积分（生成成功或返回非法 JSON 时均计费）；未配置模型返回明确中文错误。生成结果仅在响应中返回、不自动入库，用户确认后再保存 / 渲染；
  - 视频工坊「精细生成」页签默认规避广告法高风险词，生成后会自动跑投放预检；需要全自动时直接用「AI 一键成片」。

## AI 自动化：一键成片 / 优化 / 合规修复

- **拍摄脚本**：`storyboard.script` 保存 `theme / goal / audience / selling_points / hook / cta / shooting_notes`；每个镜头可带 `shot_type`（景别）、`camera_move`（运镜）、`visual`（画面怎么拍）、`action`（动作）、`material_hint`（素材建议）；AI 生成分镜会自动补齐这些字段，视频工坊「拍摄脚本」卡片可编辑并一键复制 Markdown 脚本（`shootingScriptMarkdown`）。
- **真实剪辑参数**：视频背景镜头支持 `trim_start`（素材起点秒 0~600）、`speed`（0.5~2.0 倍速）、`source_volume`（0~1 原声音量）；无音轨素材自动归零并 warning；素材剩余长度不足镜头时长会提示画面循环播放。
- **按脚本粗剪**：`POST /video-render/auto-edit`（body：`{storyboard, materials?[], platform?="douyin", transition?="fade", source_volume?, brand_id?="auto", voice?="auto", bgm?="auto", bgm_keyword?, tone?, auto_render?=false}`）：
  - 不调用大模型、不扣积分；逐条分析公司自拍视频的切点（0.9~5 秒镜头窗口）、分辨率/音轨与抽帧画质，按镜头时长和脚本字段匹配片段，尽量不复用，时长不够自动降速（最低 0.5×），留空原声时按有无口播自动取 0 或 0.25；
  - 自动补齐脚本字段、套品牌包/音色/BGM、跑预检与质量评估，`auto_render=true` 时直接渲染；返回 `{ok, storyboard, plan[], materials[], steps[], automation, preflight, quality, job, suggestions, error}`。
- **质量检测（好不好）**：`POST /video-render/preflight` 返回体自带 `quality`；也可 `POST /video-render/quality-check`：
  - 渲染前（`{storyboard|template, platform?}`）按 8 维加权评分：脚本策略 12%、开头钩子 15%、剪辑节奏 14%、画面素材 15%、声音配音 14%、文案可读性 10%、转化引导 10%、合规与平台适配 10%；真实抽帧检查图片/视频亮度、对比度、清晰度、分辨率、循环风险与实拍占比，全纯色模板封顶 72 分；输出 `score / grade(A-D) / grade_label / summary / dimensions / issues / strengths / top_actions / metrics / benchmark`，合规命中或平台阻断总分封顶 59；
  - 成片后（`{job_id, file?, platform?}`）用素材分析引擎实测成片镜头切换、时长、分辨率、帧率、音频电平，实测分占 65% + 源分镜质量 35%（无源分镜只看实测），返回 `mode="rendered"`、`actual`、`storyboard_quality` 与合并后的维度/问题/改进建议。
- **AI 一键成片**：`POST /video-render/auto-produce`（body：`{prompt?, product?, selling_points?, platform?="auto", brand_id?="auto", voice?="auto", polish?=true, auto_render?=true, ...}`）：
  - 只需一句自然语言（如「清透控油散粉，夏天通勤女生，哑光控油不假白，第二件半价，12 秒 3 个镜头」），`plan_brief` 自动解析商品 / 卖点 / 人群 / 平台 / 画幅 / 时长 / 镜数 / 风格 / 利益点 / CTA / 推荐音色与配乐关键词，非法值自动收敛到合法范围；
  - 接着自动生成分镜（可 AI 润色，失败降级保留原分镜）→ 自动套用最近保存或指定的品牌包与片尾（Logo 素材缺失自动跳过 Logo，品牌配置无效自动跳过）→ 按风格 / 平台评分或 AI 推荐自动选音色写入 `tts` → 从素材库音频里自动挑选可用 BGM（优先级：推荐关键词 > 名称含 bgm/music/配乐/伴奏/背景，跳过口播类及 ffmpeg 无法解码的损坏音频，音量 0.16；混音失败自动去除 BGM 重试）→ 合规自检与确定性禁用词替换 → 投放预检（有阻断项时调用 AI 合规修复并复检）→ `render_single` 自动渲染并校验成片；
  - 返回 `{ok, brief, storyboard, steps[], automation:{brand, voice, bgm, polished, fixed}, preflight, job, suggestions, error, model, usage}`；`steps` 每项为 `{key, name, status: done|skipped|failed, detail}`，润色 / 品牌 / 配音 / BGM / 渲染失败尽量降级继续，输入校验或分镜生成失败返回 400；
  - 规划 / 生成 / 润色 / 修复分别调用模型并按实际 token 计入积分；`app/core/video_auto.py`，提示词 `app/prompts/video_storyboard_plan.md` / `video_storyboard.md` / `video_storyboard_edit.md`。
- **AI 优化文案 / 一键合规修复**：`POST /video-render/storyboard/optimize`（body：`{storyboard, instruction?, mode?: "optimize"|"fix"}`）：
  - 校验原分镜后调用模型改写标题 / 字幕 / 口播（可选微调纯色背景颜色与单镜时长），合并时严格保留镜头数量、总时长（`_fit_durations` 精确对齐）、图片 / 视频背景镜头不被 AI 覆盖背景、品牌包、配音、BGM、画幅与 fps；
  - 所有模式都会执行确定性禁用词替换兜底（49 个高风险词映射，替换结果不再命中任何禁用词），覆盖分镜名、标题、字幕、口播、水印、免责声明、片尾标题/字幕/口播；
  - 返回 `{ok, storyboard, summary, changes[], mode, compliance_before, compliance_after, compliance, model, usage}`。

## 渲染前预检与合规

`POST /video-render/preflight`（body：`{storyboard?, template?, asset_dir?, platform}`，`platform` 默认 `douyin`）在渲染前输出：

- 平台规格：内置 `douyin`（抖音信息流/巨量引擎）、`qianchuan`（巨量千川）、`tencent`（腾讯广告/视频号）、`kuaishou`（快手磁力引擎）、`generic`（通用不限制）预设，校验画幅比例、分辨率、总时长、帧率、口播/BGM、TTS 可用性；
- 广告法合规：扫描分镜名、标题、字幕、口播以及品牌水印、免责声明、片尾标题/字幕/口播中的 49 个高风险词（绝对化用语 / 虚假承诺 / 诱导性用语），命中为阻断项；
- 文字安全区：按平台顶部状态区/底部文案组件区/右侧互动按钮区估算标题与字幕包围盒是否越界（warning）；
- 首镜钩子：首镜无标题/字幕/口播或首镜时长 >5s 给优化建议（warning）；
- 返回 `{ok, publishable, verdict, score, checks[], errors[], warnings[], compliance, safe_area, suggestions[], quality, platform, storyboard}`，`score = max(0, 100 - 20×error - 6×warning)` 为合规/平台分，`publishable = 无 error`，结论分「可直接投放 / 基本可投，建议按提示优化 / 不建议直接投放：先修复阻断项」；`quality` 为 8 维质量检测结果（评分/等级/问题/优先改进）。

## 模板与变量矩阵批量

- 分镜模板就是 `config/video_render/storyboards/*.json`：`GET /video-render/templates` 列出（含镜数/时长/分辨率/占位符/是否有口播或 BGM），`GET /video-render/templates/{name}` 读取原文；
- 保存分镜：`POST /video-render/storyboards/save`（body：`{storyboard, name?}`），先校验再落盘到 `storyboards/`，非法文件名清洗、Windows 保留名加 `_`、同名自动追加 `_2/_3`；示例：
  ```json
  {"name": "夏日模板", "storyboard": {"name": "夏日模板", "scenes": [{"duration": 2, "color": "#101828", "title": "{{标题}}", "subtitle": "{{卖点}}"}]}}
  ```
- 变量矩阵批量：`POST /video-render/render-matrix`（body：`{template? | storyboard?, variables: [{字段: 值}, ...], aspects?: ["9:16","1:1"], asset_dir?}`），逐行替换占位符后批量渲染；多行时名称追加 `_01/_02`，叠加多画幅时再追加 `_9x16/_4x5/_1x1/_16x9`；行数×画幅数 ≤20，缺变量字段直接 400。

## 多尺寸套件

- 支持 `9:16`（1080×1920）、`4:5`（1080×1350）、`1:1`（1080×1080）、`16:9`（1920×1080）；
- `POST /video-render/render` 传 `aspects: ["9:16", "1:1"]` 可一次渲染多个尺寸并返回同一个 manifest（每项带 `aspect` 与对应分辨率校验结果）。

## 审片分享、版本对比与投放数据回流

- **审片分享**：`POST /video-render/jobs/{job_id}/review-share`（`{title?, note?, expires_days?=7 (1~30), password? (1~32)}`）把渲染任务固化为审片快照，返回 `share.token`；公开审片页为 `/review/{token}`。`GET /video-render/reviews?job_id=` 查看链接、访问次数、访问日志与审片意见，`DELETE /video-render/reviews/{token}` 撤销（创建人或管理员）。
- **公开审片接口**（无需登录，带 IP/链接限流与 `no-store`/`noindex`）：`GET /review/{token}`（密码放 `X-Review-Password` header；错误码 401 需要密码 / 403 密码错误 / 404 失效或撤销）、`POST /review/{token}/feedback`（`{reviewer, decision: approve|reject|comment, comment}`，`reject` 必须写修改意见）、`GET /review/{token}/videos/{filename}?pwd=`（只允许快照内登记的成片，支持带密码播放）。审片快照不含本地路径、账号 ID 或密码哈希。
- **版本对比**：`GET /video-render/jobs/{base_job_id}/compare/{target_job_id}`，按成片条目对比分辨率/帧率/时长/体积/口播镜数/画幅，以及分镜全局配置（名称/尺寸/帧率/总时长/BGM/口播/TTS 音色与语速）和逐镜字段（时长/标题/字幕/口播文案/音色/转场/背景类型/音轨）的新增/修改/删除；如果两版同成片都录入了投放数据，会返回 `performance.delta`（ROI/CTR/CVR/CPA/CPC/CPM 变化）。
- **投放数据回流**：`POST /video-render/performance`（`{job_id, file?, platform?, date_start?, date_end?, note?, impressions, clicks, conversions, spend, revenue}`）按「任务+成片」覆盖更新，校验非负、点击 ≤ 曝光、转化 ≤ 点击；自动计算 CTR、CVR、CPC、CPA、ROI、CPM。`GET /video-render/performance?job_id=` 返回列表与汇总 `summary`，`DELETE /video-render/performance/{id}` 删除。数据落盘 `config/video_reviews.json` 与 `config/video_render/performance.json`（运行时 JSON，不入库）。

## 交付包、投放复盘与审片意见修订

- **交付包 ZIP**：`GET /video-render/jobs/{job_id}/package` 返回 `application/zip`（`Cache-Control: no-store`，临时文件响应结束后删除）。包内结构：`成片/<名>.mp4`、`分镜/<名>.json`（可编辑源分镜，优先 sidecar `source`，旧任务降级为纯色占位）、`字幕/<名>.srt`（按镜头时长生成）、`清单.md`（成片参数/校验/广告法命中/镜头文案）、`manifest.json`（去掉本地路径）、有投放数据时 `投放数据.csv`（UTF-8 BOM，含 6 项指标）、有审片链接时 `审片意见.md`。任务不存在 404，无成片 400。
- **修订源分镜**：`GET /video-render/jobs/{job_id}/storyboard?file=<成片文件>` 返回 `{job_id, file, name, aspect, from_sidecar, storyboard}`；`from_sidecar=false` 表示旧任务缺少原始素材路径，前端载入编辑器后提示检查背景。修改后重新渲染得到新任务，再用版本对比对照旧版。
- **投放复盘洞察**：`GET /video-render/performance/insights` 返回 `{generated_at, summary, ranking, top, bottom, platforms, aspects, suggestions}`：按 ROI（有消耗优先，其次 CTR/成交）排名，结合任务 manifest 自动识别画幅（9:16 / 4:5 / 1:1 / 16:9）与模板，平台/画幅分别汇总，生成带 `level`（good/warn/danger/info）的中文建议（最佳/待优化、点击率/转化率偏低、整体 ROI、画幅与平台建议）；没有数据时返回引导提示。视频工坊「审片与版本 → 投放复盘」页签可查看并复制 Markdown 复盘报告。

## 素材分析：上传准入、合规检测与 AI 修改

- 侧边栏「素材分析」页面（`/materials`）对每条视频按抖音信息流 / 巨量千川 / 腾讯广告 / 快手磁力引擎分别给出「可直接上传 / 可上传，建议优化 / 暂不能上传」结论，列出阻断项与建议优化项；卡片缩略图显示上传状态徽标。
- **上传准入判定**：技术规格（校验错误、画幅、分辨率、时长、体积、帧率、容器/编码/音轨、静音）+ 脚本广告法高风险词扫描（渲染成片优先扫描源分镜）+ AI 画面合规审查结果综合判定；每项带 `fix_type`：`ai_fix`（可改写分镜文案）/ `ai_fix_rerender`（改草稿规格后重新渲染）/ `ai_review`（先做画面检测）/ `manual`（需人工处理原片）。
- **AI 画面合规检测** `POST /materials/{id}/ai-review`（`{platform?}`）：视觉模型抽检最多 6 张关键帧，识别画面内嵌文字里的极限词、虚假承诺、站外引流/二维码、违禁内容、侵权与观感风险，结果写入 `ai_compliance` 并重算准入；页面显示风险等级/分数、问题清单（每条可单独「AI 修改」）、识别到的画面文字与合规建议。
- **AI 自动修复** `POST /materials/{id}/ai-fix`（`{platform?, instruction?, issue_ids?}`）：确定性修正画幅/帧率/时长 + 模型改写文案 + 清理高风险词，写回分镜草稿并返回 `summary/changes/notes/upload_check/detail`；不修改原始视频，已处理项标记「已在草稿修改 · 待重新渲染」，点击「用此分镜渲染」生成新成片并重新分析后即可通过准入。页面「AI 修改」按钮支持按单条问题修复（`issue_ids` 只处理选中项），「AI 自动修复可修复项（N）」一键处理当前平台全部可修复项。
- 引擎：`app/core/material_analysis.py`（`build_upload_check/refresh_upload_check` 与合规扫描）、`app/core/material_ai.py`（`review_compliance/fix_material`）。修改草稿不会改变原视频，因此原素材的准入结论仍会显示阻断并带草稿修改标记，这是预期行为。

## 流程：分镜校验 → 渲染 → 成片校验

1. **分镜校验**：检查字段 / 时长 / 画幅 / 素材存在与格式 / 路径边界，失败时返回逐条中文原因，不开始渲染。
2. **渲染**：Pillow 合成每镜画面（封面图或纯色 + 渐变遮罩 + 标题 + 字幕条；视频背景用文字透明层叠加；品牌包额外叠加 Logo、水印、底部免责声明，字幕条使用品牌主色；品牌片尾作为自动追加镜头一起渲染），ffmpeg 逐镜编码 H.264/AAC 片段 → concat 合并 → 可选混入 BGM（默认视频画质 veryfast / CRF 20，48kHz 立体声，+faststart）。
3. **成片校验**：文件大小 / 格式探针（时长、分辨率、帧率、编码、像素格式）/ 音轨（要求 AAC）/ 完整解码无报错 / 抽帧黑屏与纯色检查 / 音量检测（配置了音频时不允许静音）。

## 触发与批量方式

1. 消息里直接带分镜 JSON（或 ```json 代码块），说「渲染这个分镜」；
2. 上传分镜 JSON 附件（可多个）后说「批量渲染」；
3. 把分镜 JSON 放进 `config/video_render/storyboards/`，说「渲染 <分镜名>」或「批量渲染全部分镜」；
4. 接口：`POST /video-render/render`（单条/多尺寸）、`POST /video-render/batch`（批量）、`POST /video-render/preflight`（投放预检+质量评估）、`POST /video-render/quality-check`（分镜/成片质量检测）、`POST /video-render/auto-edit`（按脚本自拍素材粗剪）、`GET /video-render/platforms`（平台预设与画幅）、`GET /video-render/templates` 与 `GET /video-render/templates/{name}`（模板列表/原文）、`POST /video-render/storyboards/save`（保存分镜）、`POST /video-render/render-matrix`（变量矩阵批量）、`POST /video-render/storyboard/generate`（AI 生成分镜）、`POST /video-render/storyboard/optimize`（AI 优化 / 合规修复）、`POST /video-render/auto-produce`（AI 一键成片）、`GET|POST /video-render/assets` / `GET|DELETE /video-render/assets/{filename}`（工坊素材库）、`GET|POST /video-render/brands` / `DELETE /video-render/brands/{brand_id}`（品牌包预设）、`GET /video-render/jobs/{job_id}`、`GET /video-render/jobs/{job_id}/videos/{文件名}`（下载成片）、`POST /video-render/jobs/{job_id}/validate`（重新校验）、`GET /video-render/jobs/{job_id}/package`（交付 ZIP）、`GET /video-render/jobs/{job_id}/storyboard`（修订源分镜）、`POST /video-render/jobs/{job_id}/review-share`（生成审片链接）、`GET /video-render/reviews` / `DELETE /video-render/reviews/{token}`（审片列表/撤销）、`GET /review/{token}` / `POST /review/{token}/feedback` / `GET /review/{token}/videos/{文件名}`（公开审片）、`GET /video-render/jobs/{base_job_id}/compare/{target_job_id}`（版本对比）、`GET|POST /video-render/performance` / `DELETE /video-render/performance/{id}`（投放回流）、`GET /video-render/performance/insights`（投放复盘洞察）；
5. 侧边栏「视频工坊」页面（`/video-studio`）：可视化分镜编辑、拍摄脚本与每镜景别/运镜/画面/动作/素材建议、视频剪辑参数（素材起点/倍速/原声音量）、手机预览、保存分镜、投放预检与 8 维质量检测、多尺寸渲染与模板批量生成弹窗；顶部提供「AI 一键成片」弹窗（默认一键成片页签：一句话需求 + 平台 / 品牌包 / 音色下拉 + AI 润色 / 自动渲染开关 + 轮转步骤进度；另有「精细生成」页签：商品简报 → 生成分镜并自动预检）、「按脚本粗剪」弹窗（选素材库视频 → 自动切镜头选段 → 套品牌/音色/BGM → 可选自动渲染）、「素材库」弹窗（按图片/视频/音频分类上传、搜索、复制文件名、删除）；场景区「AI 优化文案」按钮可填自定义要求并自动重新预检，预检面板「AI 一键修复」按钮修复合规 / 文案问题并自动重新预检；全局设置支持分组音色 × 风格变体、BGM 素材下拉与品牌包开关（Logo / 主色 / 水印 / 免责声明 / 片尾及口播，可套用、保存、更新、删除品牌预设）；镜头背景也从素材库下拉选择；结果区「打包下载」下载交付 ZIP、「检测成片好不好」打开成片实测质量报告；顶部「审片与版本」弹窗提供版本对比 / 审片分享 / 投放数据 / 投放复盘四个页签；审片卡片支持「按意见修订」将源分镜载入编辑器并展示意见；公开审片页为 `/review/:token`。

## 输出与报告

- 成片与 `manifest.json` 落在 `config/video_render/output/<job_id>/`，同目录带 `<分镜名>.render.json`（分镜摘要 + 单条渲染校验明细）。
- 对话中返回 Markdown 报告：每条分镜的成片文件名、时长、分辨率、校验结论与未通过原因；全部校验项明细列在下方。
- 单次批量最多 20 条分镜；批量任务内单条失败不影响其他分镜，报告会逐条列出失败原因。

## 常见失败与处理

- 「背景图片/音频不存在」：把素材放到 `config/video_render/assets/`，路径写相对文件名；或放到分镜 JSON 同目录。
- 「路径超出允许目录」：只允许引用 `config/video_render/` 内素材，禁止 `../` 越界。
- 「duration 必须…」：每镜时长 0.4~30 秒，总时长 ≤ 600 秒。
- 「width/height 必须是偶数」：yuv420p 编码要求宽高为偶数。
- 成片校验「疑似黑屏 / 画面为纯色」：检查分镜是否只有纯色背景且没有 title/subtitle。
- 成片校验「音频静音」：检查 `audio` / `bgm` 文件是否为静音音频。
- 「没有可用 TTS」：配置 `VIDEO_TTS_API_BASE` 在线语音接口，或在带中文语音的 Windows 环境运行；也可改用镜内 `audio` 音频文件。
- 「变量表缺少字段」：检查 `variables` 每行是否包含模板里出现的全部 `{{占位符}}` 字段名。
- 「单次最多渲染 20 条」：减少变量表行数或减少同时勾选的画幅数。
- 预检命中极限词：删除或替换为客观描述（如把「全网最低」改为具体活动价/到手价）；字幕进入底部安全区可缩短文案或调整分镜比例/平台。
- 「品牌 Logo不存在 / Logo 素材不存在」：先到视频工坊「素材库」上传图片，品牌包 / 分镜的 `brand.logo` 只填素材库文件名（不要带路径）。
- 「brand.brand_color 需为 #RRGGBB」：品牌主色只接受 3 位或 6 位十六进制颜色，如 `#2563EB` / `#F60`。
- 「添加品牌片尾后超过最多 40 镜」：减少源分镜数量，或取消品牌片尾再渲染。
- 「尚未配置可用模型，无法使用 AI 生成分镜」：先到设置页配置可用的模型服务；或手动编写分镜 JSON 再预检、渲染。
- 「目标时长与镜头数不匹配」：AI 生成分镜需满足 `1.5×镜数 ≤ 目标时长 ≤ 8×镜数`（如 5 镜支持 7.5~40 秒），调整镜头数或时长后重试。
- AI 一键成片里某一步 `status=failed`：其余步骤会尽量降级继续并保留已生成分镜；`brief` / `storyboard` / `steps[].detail` 会说明原因（如润色失败已跳过、BGM 不可用已自动去除、渲染失败 error），可直接在编辑器手动调整或重试。
- 「AI 优化 / 合规修复」提示当前分镜校验未通过：先修复分镜结构或素材路径错误（如缺失 BGM / Logo 文件）再优化；该接口不会替你绕过结构校验。
- 按脚本粗剪提示「没有可用自拍视频素材」：先到视频工坊「素材库」上传 mp4/mov/webm 等视频，或在弹窗中勾选要使用的素材；素材时长不够时系统会自动降速（最低 0.5×）并在必要时循环播放，质量报告会标出循环/复用风险。
- 质量分低：先看报告的 `top_actions` 与 `issues[].advice`（常见：平均镜头超过 4 秒要拆镜、全纯色画面要换实拍素材、口播语速超过 7 字/秒要缩短文案、首镜超过 3.5 秒要提前钩子、无 CTA/利益点要补转化引导）；改完可重新跑预检/质量检测，成片用 `quality-check` 传 `job_id` 复测。
- 素材分析「AI 修改」后仍显示「暂不能上传」：正常——修复只写回分镜草稿，原视频文件未变；按「已在草稿修改 · 待重新渲染」提示点击「用此分镜渲染」，新成片重新分析后准入即会更新。
- 素材分析「尚未进行画面合规检测」：点击「AI 视觉合规检测」（会消耗视觉模型额度）；未配置视觉模型时先到设置页选择具备视觉能力的模型。
- 素材分析提示「需人工处理」：静音/无音轨、画面构图、原片内嵌二维码或联系方式等无法靠改写分镜解决，需要换素材或重新拍摄/剪辑后重新上传。
- 素材分析「AI 自动修复」只能修当前平台的阻断/建议项；切换平台后按该平台规格重新修复并渲染。