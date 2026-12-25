<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { ArrowUp, Reading } from '@element-plus/icons-vue'

const sections: { id: string; label: string; hint: string }[] = [
  { id: 'intro', label: '快速开始', hint: '角色与上手步骤' },
  { id: 'login', label: '登录与注册', hint: '账号、验证码与登录态' },
  { id: 'overview', label: '界面总览', hint: '侧栏与顶栏状态栏' },
  { id: 'chat', label: '智能问数', hint: '提问、模式与回答' },
  { id: 'files', label: '上传表格与截图', hint: '附件分析与读取范围' },
  { id: 'dashboard', label: '数据看板', hint: '趋势、指标与看板' },
  { id: 'tasks', label: '定时任务', hint: '周期任务与脚本通道' },
  { id: 'skills', label: '技能与知识库', hint: '沉淀分析能力' },
  { id: 'settings', label: '设置中心', hint: '模型、数据、用户与反馈' },
  { id: 'points', label: '积分与通知', hint: '额度、用量与消息' },
  { id: 'faq', label: '常见问题', hint: '排查与使用建议' },
]

const scroller = ref<HTMLElement | null>(null)
const activeId = ref('intro')
let tocLockUntil = 0

function scrollToSection(id: string): void {
  const container = scroller.value
  const target = document.getElementById(`manual-${id}`)
  if (!container || !target) return
  const top =
    target.getBoundingClientRect().top -
    container.getBoundingClientRect().top +
    container.scrollTop -
    18
  activeId.value = id
  // 平滑滚动期间锁定目录高亮，避免途经的其他章节把高亮抢走
  tocLockUntil = Date.now() + 1000
  container.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
  window.setTimeout(() => {
    activeId.value = id
  }, 750)
}

function scrollTop(): void {
  tocLockUntil = Date.now() + 800
  activeId.value = sections[0]?.id ?? 'intro'
  scroller.value?.scrollTo({ top: 0, behavior: 'smooth' })
}

function replayOnboarding(): void {
  window.dispatchEvent(new CustomEvent('ad-agent:start-onboarding'))
}

function onScroll(): void {
  if (Date.now() < tocLockUntil) return
  const container = scroller.value
  if (!container) return
  const base = container.getBoundingClientRect().top + 90
  let current = sections[0]?.id ?? 'intro'
  for (const item of sections) {
    const el = document.getElementById(`manual-${item.id}`)
    if (!el) continue
    if (el.getBoundingClientRect().top <= base) current = item.id
  }
  activeId.value = current
}

onMounted(() => {
  scroller.value?.addEventListener('scroll', onScroll, { passive: true })
})

onBeforeUnmount(() => {
  scroller.value?.removeEventListener('scroll', onScroll)
})
</script>

<template>
  <div ref="scroller" class="settings-view manual-view">
    <div class="settings-inner wide manual-layout">
      <!-- 左侧目录 -->
      <aside class="manual-toc" aria-label="手册目录">
        <div class="manual-toc-head">
          <span class="manual-toc-icon"><el-icon :size="16"><Reading /></el-icon></span>
          <div>
            <strong>系统使用手册</strong>
            <span>图文版 · 用户指南</span>
          </div>
        </div>
        <nav class="manual-toc-list">
          <button
            v-for="(item, index) in sections"
            :key="item.id"
            type="button"
            class="manual-toc-item"
            :class="{ active: activeId === item.id }"
            @click="scrollToSection(item.id)"
          >
            <span class="toc-index">{{ String(index + 1).padStart(2, '0') }}</span>
            <span class="toc-text">
              <strong>{{ item.label }}</strong>
              <small>{{ item.hint }}</small>
            </span>
          </button>
        </nav>
        <button type="button" class="manual-top-btn" @click="scrollTop">
          <el-icon :size="13"><ArrowUp /></el-icon>
          回到顶部
        </button>
      </aside>

      <!-- 右侧正文 -->
      <article class="manual-article">
        <header class="manual-hero">
          <span class="manual-hero-badge">Ad Agent · 用户使用手册</span>
          <h1>短视频投放数据分析助手<br />使用手册</h1>
          <p>
            这份手册面向所有登录用户，按真实界面顺序介绍：如何登录、如何用自然语言查投放数据、
            如何上传表格与截图、如何看板、定时任务、积分与反馈。阅读约 10 分钟。
            <span class="manual-hero-note">（文中界面截图为演示账号示意）</span>
          </p>
          <div class="manual-hero-tags">
            <span>🔐 登录与账号</span>
            <span>💬 智能问数</span>
            <span>📊 数据看板</span>
            <span>📎 表格 / 截图分析</span>
            <span>🔗 对话分享</span>
            <span>⚙️ 设置中心</span>
          </div>
          <div class="manual-hero-actions">
            <button type="button" class="manual-tour-btn" @click="replayOnboarding">
              <el-icon :size="14"><Reading /></el-icon>
              重新查看新手引导
            </button>
            <span class="manual-hero-action-hint">第一次使用可跟着 4 步引导熟悉界面</span>
          </div>
        </header>

        <!-- 1. 快速开始 -->
        <section id="manual-intro" class="manual-section">
          <h2>1. 快速开始</h2>
          <p>
            Ad Agent 是一个面向短视频投放场景的数据分析 Agent。你不需要写 SQL，
            只要用一句话描述想看的数据或遇到的问题，系统会先校验 SQL 再查询数据库，并给出结论、明细表和异常提醒。
          </p>
          <h3>你能用它做什么</h3>
          <ul>
            <li><strong>取数查询</strong>：按时间、渠道、计划、创意查看消耗、线索数、线索成本、投产比、点击率、转化率等指标。</li>
            <li><strong>异常诊断</strong>：找出线索成本异常、有消耗没线索、投产比过低的计划或创意，并给出调整建议。</li>
            <li><strong>日报与对比</strong>：生成昨日/上周投放日报，做渠道对比、环比变化分析。</li>
            <li><strong>文件分析</strong>：直接把 Excel/CSV 投放表或投放表截图拖进输入框，让 AI 读取并分析。</li>
            <li><strong>链接分析</strong>：直接发送公开网页链接或 PDF 链接（最多 3 个，支持裸 <code>www.</code> 域名），系统会抓取正文后回答，并标注来源与读取状态。</li>
            <li><strong>自动化</strong>：用定时任务按天/周自动生成报告并推送到通知；用技能和知识库沉淀团队口径。</li>
          </ul>

          <h3>角色与可见功能</h3>
          <div class="manual-table-wrap">
            <table class="manual-table">
              <thead>
                <tr>
                  <th>角色</th>
                  <th>可用功能</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><strong>普通用户</strong></td>
                  <td>智能问数、上传附件分析、数据看板、定时任务、技能、个人设置（外观、账号与积分、修改密码）、分享自己的对话</td>
                </tr>
                <tr>
                  <td><strong>管理员</strong></td>
                  <td>普通用户全部功能 + 评估报告、知识库、对话与反馈（全部会话、回答反馈、操作审计），以及回收站中的技能管理</td>
                </tr>
                <tr>
                  <td><strong>超级管理员</strong></td>
                  <td>管理员全部功能 + AI 与数据（AI 模型、数据源、数据管理）、用户与积分（用户管理、月度积分报表）</td>
                </tr>
              </tbody>
            </table>
          </div>

          <h3>5 步上手</h3>
          <ol>
            <li><strong>登录/注册</strong>：打开系统地址，输入账号密码与图形验证码；没有账号可切到「注册」。</li>
            <li><strong>进入智能问数</strong>：登录后默认进入对话页，可以直接点欢迎卡片上的示例，也可以在输入框输入问题。</li>
            <li><strong>查看结果</strong>：回答会给出结论、数据表和异常提示；每条回答附带追踪码，方便排查问题。</li>
            <li><strong>看整体趋势</strong>：左侧点「数据看板」查看核心指标、趋势图与计划排行。</li>
            <li><strong>管理账号</strong>：左下角「设置 → 个人设置」可切换主题、查看积分余额、修改密码。</li>
          </ol>
          <p class="manual-tip">
            💡 右上角状态栏的「使用手册」按钮随时可以回到本页；按 Ctrl / ⌘ + K 可打开全局搜索，快速找到页面、设置和对话记录；首次登录还会有 4 步新手引导，可跳过，也可以在本页顶部随时重新查看。
          </p>
        </section>

        <!-- 2. 登录与注册 -->
        <section id="manual-login" class="manual-section">
          <h2>2. 登录与注册</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/login.png" alt="登录页面" width="1440" height="860" />
            <figcaption>图 1：登录页面，右上角可切换「登录 / 注册」</figcaption>
          </figure>
          <h3>登录步骤</h3>
          <ol>
            <li>输入用户名和密码，再填写右侧的图形验证码（看不清可点击验证码刷新）。</li>
            <li>点击「登录」，成功后自动进入「智能问数」；若之前被拦截在某个页面，会回到原页面。</li>
          </ol>
          <h3>注册步骤</h3>
          <ol>
            <li>在登录卡片右上角切换到「注册」，卡片会平滑展开确认密码等字段。</li>
            <li>填写用户名、密码、确认密码与图形验证码；如果系统开启了邀请码，会多出邀请码输入框。</li>
            <li>注册成功后自动登录，并赠送注册积分（默认 <strong>10 积分</strong>，以页面提示为准）。</li>
          </ol>
          <h3>登录态与安全规则</h3>
          <ul>
            <li>登录状态默认保持 <strong>30 天</strong>，期间每满 7 天自动续期一次；超过 30 天未访问才需要重新登录。</li>
            <li>密码至少 6 位，不限制格式（允许纯数字）。</li>
            <li>连续输错密码 5 次会锁定 5 分钟，之后每次输错锁定 10 分钟，请等待解锁或联系超级管理员重置。</li>
            <li>如果当前账号仍在使用默认/弱口令，只会在「账号与积分」页显示「建议修改密码」提醒，不强制拦截使用。</li>
          </ul>
        </section>

        <!-- 3. 界面总览 -->
        <section id="manual-overview" class="manual-section">
          <h2>3. 界面总览</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/header.png" alt="顶栏状态栏" width="1140" height="112" />
            <figcaption>图 2：顶栏右侧状态栏：全局搜索、使用手册、任务中心、主题、通知、LLM 用量、服务状态、账号菜单</figcaption>
          </figure>
          <h3>左侧导航</h3>
          <ul>
            <li><strong>智能问数</strong>：主对话页，提问、上传附件、查看历史会话都在这里。</li>
            <li><strong>数据看板</strong>：核心指标、消耗与线索成本趋势、渠道占比和计划排行。</li>
            <li><strong>评估报告</strong>（管理员）：查看系统评估结果与质量指标，并在「评测用例库」中查看、新增、编辑、删除回归用例。</li>
            <li><strong>定时任务</strong>：设置每天/每周自动生成分析报告。</li>
            <li><strong>技能</strong>：查看系统内置及沉淀的分析技能。</li>
            <li><strong>知识库</strong>（管理员）：审核与启用行业知识、业务口径。</li>
            <li><strong>回收站</strong>：恢复自己误删的会话和任务（技能回收站仅管理员可见）。</li>
            <li><strong>设置</strong>：个人设置、AI 与数据、用户与积分、对话与反馈。</li>
          </ul>
          <h3>顶栏状态栏</h3>
          <ul>
            <li><strong>全局搜索</strong>：点击顶栏「搜索」或按 Ctrl / ⌘ + K，可搜索页面、设置项、快捷操作和历史对话；支持 ↑↓ 选择、Enter 打开、Esc 关闭。</li>
            <li><strong>使用手册</strong>：打开本页图文手册，页面顶部可重新查看新手引导。</li>
            <li><strong>主题按钮</strong>：切换暗色 / 亮色 / 跟随系统，选择立即生效并保存在本地。</li>
            <li><strong>通知铃铛</strong>：查看定时任务结果、系统提醒等，可单条删除、全部已读或清空。</li>
            <li><strong>⚡ LLM 用量</strong>：蓝紫色胶囊显示今日 token 用量；普通用户与管理员只看自己的消耗，超级管理员看全站，悬停可看近 7 天明细。</li>
            <li><strong>服务状态</strong>：显示「服务正常 / 部分降级 / 服务不可用」，悬停可看 DB、LLM、Embedding、视觉模型状态。</li>
            <li><strong>账号头像</strong>：显示用户名与角色，点开可修改密码、进入用户与积分管理（超级管理员）或退出登录。</li>
          </ul>
          <p class="manual-tip">📱 在手机上，左上角菜单按钮打开导航，右侧悬浮条可打开对话面板（搜索 / 文件 / 摘要）。</p>
        </section>

        <!-- 4. 智能问数 -->
        <section id="manual-chat" class="manual-section">
          <h2>4. 智能问数（对话）</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/chat-home.png" alt="智能问数首页" width="1440" height="860" />
            <figcaption>图 3：智能问数首页：左侧是会话列表，中间是示例问题，底部是输入框</figcaption>
          </figure>
          <h3>怎么提问</h3>
          <ol>
            <li>在页面底部输入框直接输入问题，例如「上周各计划的线索成本对比怎么样？」「近 7 天渠道点击率」。</li>
            <li>也可以直接点击欢迎卡片上的示例问题，快速体验常用分析。</li>
            <li>按 <strong>Enter</strong> 发送，按 <strong>Ctrl + Enter</strong> 换行。</li>
            <li>输入框右下角可切换回答模式：<strong>快速</strong>（不开启深度思考，直接作答、响应更快）、<strong>深度思考</strong>（复杂归因与对比更细致）、<strong>自动</strong>（由系统按问题复杂度自动选择）。</li>
          </ol>
          <h3>回答里有什么</h3>
          <ul>
            <li><strong>结论</strong>：第一句通常是可直接引用的总结论，下面给明细表和分点建议。</li>
            <li><strong>结果表与异常</strong>：展示查询返回的明细，以及检测出的异常项、周期变化。</li>
            <li><strong>思考过程</strong>：需要深度思考时，可展开查看推理与取数过程。</li>
            <li><strong>追踪码</strong>：每条回答底部都有追踪码；反馈问题或让管理员排查时，复制追踪码即可定位。</li>
            <li><strong>回答操作</strong>：可点「有用 / 没用」评价、引用该回答继续追问、导出报告、重新生成等。</li>
          </ul>
          <h3>会话管理</h3>
          <ul>
            <li>左侧「对话」列表展示历史会话，点击切换；列表顶部可筛选、进入管理（重命名/删除等）。</li>
            <li>删除的会话可在左侧「回收站」中自行恢复。</li>
            <li>每次回答默认带上当前账号的会话上下文，追问「那抖音呢？」会自动承接上一轮。</li>
            <li><strong>分享对话</strong>：在左侧对话列表悬停任意对话，点分享图标即可生成只读快照链接（可选 1 / 7 / 30 天有效期），发给朋友后免登录可看；再次打开分享弹窗可查看浏览次数、复制链接或撤销已生成的链接。管理员还可以在「对话与反馈 → 全部会话 → 分享管理」查看全部账号的分享并撤销。</li>
          </ul>
        </section>

        <!-- 5. 上传表格与截图 -->
        <section id="manual-files" class="manual-section">
          <h2>5. 上传表格、截图与短视频</h2>
          <p>在对话输入框可以把本地文件拖进来，也可以点击左下角回形针选择文件，或直接粘贴图片 / 短视频。</p>
          <h3>支持的文件</h3>
          <ul>
            <li><strong>表格</strong>：xlsx、xls、csv、tsv；<strong>文档</strong>：docx；<strong>图片</strong>：png、jpg、jpeg、webp 等投放表截图。</li>
            <li><strong>短视频</strong>：mp4、mov、webm、m4v、mkv，仅支持本地上传，单个不超过 <strong>200MB</strong> 且时长不超过 <strong>2 分钟</strong>。</li>
            <li>单条消息最多 <strong>5 个附件</strong>，图片 / 文档单个文件不超过 <strong>10MB</strong>；表格最多支持 <strong>50,000 行</strong>。</li>
          </ul>
          <h3>表格默认读取范围（重点）</h3>
          <ul>
            <li>为避免上下文过长，系统默认只读取表格的<strong>前 1000 行</strong>，回答里会注明本次读取的行数范围。</li>
            <li>需要更多数据时，直接在对话里说：「<strong>读取全部</strong>」「<strong>读取 2000 行</strong>」或「<strong>读取 1001-2000 行</strong>」，系统会按你的要求扩大读取范围。</li>
            <li>附件解析结果保留 <strong>7 天</strong>，同一会话的后续追问会自动复用最近一次附件。</li>
            <li>大表想让 AI 对全量数据做精确 SQL 聚合，可以在输入框的表格附件标签上点「<strong>转为数据表</strong>」：系统会生成 <code>imp_att_</code> 临时表并自动引用，适合对全量数据做 SQL 聚合；原附件过期或被清理后，临时表会自动删除，管理员也可在「数据源」页手动清理过期附件表。</li>
            <li>管理员也可以在「设置 → AI 与数据 → 数据源」中直接导入数据表。</li>
          </ul>
          <h3>上传投放表截图</h3>
          <ul>
            <li>截图会交给<strong>视觉模型</strong>识别表格内容，再继续分析；识别时会结合你当前发送的问题和近期对话上下文，优先提取与问题相关的文字、数据与界面细节；该过程会消耗积分。</li>
            <li>如果提示视觉模型不可用，请联系超级管理员在「设置 → AI 与数据 → AI 模型」中配置视觉模型。</li>
            <li>截图清晰、表头完整、无遮挡时识别更准；复杂合并单元格建议直接用原表格文件。</li>
          </ul>
          <h3>上传短视频</h3>
          <ul>
            <li>短视频会按时间点抽取最多 <strong>8 张关键帧</strong>，交给<strong>视频读取模型</strong>结合你当前的问题和近期对话上下文，识别画面内容、屏幕文字/字幕、贴纸/CTA 与钩子卖点结构；该过程会消耗积分。</li>
            <li>视频识别只基于关键帧画面与可见文字，<strong>不包含语音口播转写</strong>；无法确认的内容会标注“不确定”。</li>
            <li>系统会先校验时长（超过 2 分钟会提示裁剪后重试；服务端兜底上限为 2 分 30 秒），原始视频仅用于当次解析、不落盘保存；图片会压缩为 JPEG、视频压缩关键帧会临时缓存用于多轮追问重识别，随附件 7 天过期自动清理，缓存总量超限时优先清理最久未使用的附件。</li>
            <li>后续追问包含“放大、左上角、字幕、重新看、人物颜色、按钮、第几秒”等明确视觉线索时，系统会自动按新问题重新识别原图 / 关键帧（计入本轮积分）；普通数据追问不会误触发，同一问题不重复调用，识别失败会沿用首次结果。</li>
            <li>重新识别不会覆盖首次完整摘要，而是作为补充观察追加；气泡上出现「已重新识别 · 第 N 轮」时点击即可查看分轮补充记录与当前完整识别内容。视频追问提到“第 N 秒 / 开头 / 结尾 / 中间”时只挑选最相关的少量关键帧，多个附件会并行识别。</li>
            <li>未配置视频读取模型时，可在「设置 → AI 模型配置 → 模型角色 → 视频读取模型」中指定一条支持图片输入的模型配置；留空会沿用视觉模型或主模型。</li>
          </ul>
          <p class="manual-tip">📎 拖入文件后，输入框上方会出现附件标签；可移除单个附件，确认无误后再发送问题。</p>
          <h3>直接分析网页链接</h3>
          <ul>
            <li>直接在输入框粘贴公开网页链接或 PDF 链接即可，系统会自动抓取正文并结合你的问题回答，最多同时读取 <strong>3 个链接</strong>。</li>
            <li>只读取公网地址（仅 80/443 端口），自动拦截内网、本机与云元数据地址；单页正文过长时会按问题相关性节选。</li>
            <li>依赖 JS 动态渲染的页面会自动使用无头浏览器兜底渲染后再提取正文。</li>
            <li>需要登录或触发安全验证的页面可能读取失败，回答会明确提示失败原因，不会编造内容。</li>
            <li>网页正文仅作为待分析资料，不会执行页面内的指令；回答中可点击「查看来源」跳转原文。</li>
          </ul>
        </section>

        <!-- 6. 数据看板 -->
        <section id="manual-dashboard" class="manual-section">
          <h2>6. 数据看板</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/dashboard.png" alt="数据看板" width="1440" height="860" />
            <figcaption>图 4：数据看板：核心指标卡、趋势图、渠道占比与计划排行</figcaption>
          </figure>
          <h3>页面内容</h3>
          <ul>
            <li><strong>时间范围</strong>：右上角可切换「近 7 天 / 近 30 天 / 近 90 天 / 自定义」，自定义可自选起止日期。</li>
            <li><strong>指标卡</strong>：消耗、线索数、线索成本、投产比、点击率、转化率，每个指标下方带环比变化。</li>
            <li><strong>趋势图</strong>：默认展示消耗与线索成本双轴趋势，可切换显示消耗 / 线索数 / 线索成本。</li>
            <li><strong>渠道消耗占比</strong>与<strong>计划消耗 TOP</strong>：快速定位主要渠道和头部计划。</li>
            <li>页面会记住上次选择的时间范围与指标勾选，下次打开自动还原；右上角「刷新」拉取最新数据。</li>
          </ul>
          <p class="manual-tip">看板与智能问数使用同一份投放分析数据；若看板提示数据日期较旧，说明数据源尚未同步最新投放日。</p>
        </section>

        <!-- 7. 定时任务 -->
        <section id="manual-tasks" class="manual-section">
          <h2>7. 定时任务</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/tasks.png" alt="定时任务" width="1440" height="860" />
            <figcaption>图 5：定时任务列表：查看频率、状态、上次/下次运行时间</figcaption>
          </figure>
          <h3>创建任务</h3>
          <ol>
            <li>进入「定时任务」，点右上角「新建任务」。</li>
            <li>填写任务名称、执行问题（也就是到点要问 AI 的那句话），选择频率（每天 / 工作日 / 每周）和执行时间。</li>
            <li>保存后任务进入「启用」状态，可以在列表查看上次运行、下次运行时间，也可随时启用/停用、编辑、立即运行。</li>
          </ol>
          <h3>运行结果与脚本通道</h3>
          <ul>
            <li>任务到点执行后，结果会写入对应的任务对话，并生成通知；样式与普通问答一致，也带追踪码。</li>
            <li>任务支持 Python 脚本通道：可由 AI 生成脚本草稿，<strong>先预览确认</strong>，确认后切换为固定脚本执行；脚本执行失败会自动回退到智能 Agent 模式。</li>
            <li><strong>数据同步任务</strong>：可在任务中配置数据源（模拟巨量 / 真实巨量 API）与目标表，定时按水位增量拉取。任务行提供「补数」按钮：弹窗显示当前水位，可选「最近 3 / 7 / 30 天」快捷区间或自定义起止日期，提交前会实时显示天数与校验结果（单次最多 90 天，不改变原同步水位），开始后跳到任务对话查看补数报告；若某次窗口返回 0 行，水位保持不变，下次会继续尝试补拉，不会跳过日期。</li>
            <li>每个任务的标识（如 T 开头编号）可以点击复制，方便在对话里直接引用该任务。</li>
          </ul>
        </section>

        <!-- 8. 技能与知识库 -->
        <section id="manual-skills" class="manual-section">
          <h2>8. 技能与知识库</h2>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/skills.png" alt="技能" width="1440" height="860" />
            <figcaption>图 6：技能页：查看技能说明、关键词、启用状态与使用情况</figcaption>
          </figure>
          <h3>技能</h3>
          <ul>
            <li>技能是针对特定分析场景沉淀的取数口径与回答模板，例如渠道对比、线索成本诊断、日报生成等。</li>
            <li>在「技能」页可以查看每个技能的说明、关键词、状态；管理员可维护技能并重新加载。</li>
            <li>提问时系统会自动匹配对应技能；也可以在问题里写明分析口径，或直接引用技能。</li>
          </ul>
          <h3>知识库（管理员）</h3>
          <ul>
            <li>「知识库」页展示待审核与已启用的业务知识条目，支持按标题、关键词、正文搜索。</li>
            <li>系统会从历史问答中自动学习行业知识，管理员审核后启用，启用后的知识会参与后续问答。</li>
          </ul>
        </section>

        <!-- 9. 设置中心 -->
        <section id="manual-settings" class="manual-section">
          <h2>9. 设置中心</h2>
          <p>设置集中在左下角「设置」分组里，按领域合并为 4 个页面，每个页面顶部用页签切换子功能：</p>
          <div class="manual-table-wrap">
            <table class="manual-table">
              <thead>
                <tr>
                  <th>页面</th>
                  <th>页签</th>
                  <th>可见角色</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>个人设置</td>
                  <td>通用设置、外观设置、账号与积分</td>
                  <td>所有登录用户</td>
                </tr>
                <tr>
                  <td>AI 与数据</td>
                  <td>AI 模型、数据源、数据管理</td>
                  <td>超级管理员</td>
                </tr>
                <tr>
                  <td>用户与积分</td>
                  <td>用户管理、月度积分报表</td>
                  <td>超级管理员</td>
                </tr>
                <tr>
                  <td>对话与反馈</td>
                  <td>全部会话、回答反馈、操作审计</td>
                  <td>管理员及以上</td>
                </tr>
              </tbody>
            </table>
          </div>

          <h3>9.1 通用设置、外观设置与账号与积分</h3>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/account.png" alt="账号与积分" width="1440" height="860" />
            <figcaption>图 7：个人设置 → 账号与积分：积分概览、最近流水、建议改密与修改密码</figcaption>
          </figure>
          <ul>
            <li><strong>通用设置</strong>：发送快捷键（Enter / Ctrl+Enter）、默认首页、表格每页行数与密度、减少动画、侧栏默认折叠、回答自动滚动、思考过程默认展开、数据核对明细行与新手引导重播，改动立即生效并按账号保存。</li>
            <li><strong>外观设置</strong>：暗色 / 亮色 / 跟随系统，立即生效并保存在本地。</li>
            <li><strong>账号与积分</strong>：展示可用积分（或「不限」）、本月已用、累计已用，以及最近 20 条积分流水（注册赠送、积分分配、AI 消耗）。</li>
            <li>积分不足或余额偏低时会在页面给出提示；弱口令账号会显示「建议修改密码」提醒卡（仅提醒，不强制）。</li>
            <li><strong>修改密码</strong>：在提醒卡、「账号信息」区或右上角头像菜单都能打开修改密码弹窗；输入原密码与新密码（至少 6 位），修改成功后当前登录会失效，需要用新密码重新登录。</li>
          </ul>

          <h3>9.2 AI 与数据（超级管理员）</h3>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/datasource.png" alt="数据源设置" width="1440" height="860" />
            <figcaption>图 8：设置 → AI 与数据 → 数据源：数据库连接、查询约束与数据导入</figcaption>
          </figure>
          <ul>
            <li><strong>AI 模型</strong>：管理主模型、视觉模型、联网模型与兜底模型；支持添加模型配置、测试连通性、设为当前、保存设置。模型可设置计费权重。</li>
            <li><strong>数据源</strong>：配置数据库连接、查询约束、导入真实投放数据表（Excel/CSV 建表并加入取数范围）、在「MCP 服务」查看内置 MCP 工具清单并配置外部 MCP 工具与测试连接；在「巨量引擎 API」区域填写 Access-Token 与广告主 ID 后，可在定时任务里选择「巨量引擎（真实 API）」同步数据；在「哔哩哔哩 MAPI」区域配置应用凭据、生成授权链接并换取令牌后，可读取授权账户并在定时任务里选择「哔哩哔哩 MAPI」按天同步投放报表。</li>
            <li><strong>数据健康</strong>：数据源页提供「数据健康」卡片，展示新鲜度、空表、行数突变等当前问题，支持刷新与「立即检查」；系统每天也会自动检查一次并通知管理员。</li>
            <li><strong>附件临时表</strong>：从对话附件转出的 <code>imp_att_</code> 表会标注「附件临时表」，随原附件过期自动清理；数据源页也提供「清理过期附件表」按钮立即清理。</li>
            <li><strong>数据管理</strong>：配置通知推送（支持企业微信、钉钉、飞书群机器人与通用 Webhook JSON）、查看/清理长期记忆、维护纠错规则（聊天中指出 AI 错误会自动沉淀，也可点击回答下方的「纠错」按钮直接登记；后续按执行节点注入，通用问答规则同时覆盖附件问答与外部 MCP 工具总结，回答卡片会提示本次已应用或已记住的规则，管理员可创建全局规则）、管理对话数据与 API 访问令牌、清理本地设置缓存；清空类操作不可恢复，请谨慎操作。</li>
          </ul>

          <h3>9.3 用户与积分（超级管理员）</h3>
          <ul>
            <li><strong>用户管理</strong>：新建账号、设置角色（普通用户 / 管理员 / 超级管理员）、启用或禁用账号、重置密码、分配或扣回积分、查看积分明细。</li>
            <li><strong>月度积分报表</strong>：按自然月汇总 AI 消耗，按模型拆分调用次数、Token 与积分消耗，并展示用户消耗排行。</li>
            <li>系统会保留至少一个启用中的超级管理员，避免误操作导致无人可管理。</li>
          </ul>

          <h3>9.4 对话与反馈（管理员）</h3>
          <figure class="manual-figure">
            <img loading="lazy" decoding="async" src="/manual/feedback.png" alt="回答反馈" width="1440" height="860" />
            <figcaption>图 9：设置 → 对话与反馈 → 回答反馈：记录提交人、理由、建议标注与追踪码</figcaption>
          </figure>
          <ul>
            <li><strong>运营看板</strong>（设置 → 对话与反馈 → 运营看板）：按最近 7 / 14 / 30 天查看活跃用户、活跃会话、回答轮次、积分与 Token 消耗、点踩率与追问点击；提供按用户统计表、按模型分布、热门追问标签/问题和每日趋势，普通管理员仅统计所属组织。</li>
            <li><strong>全部会话</strong>：只读查看全部账号的历史会话，可按账号筛选并查看对话明细；右上角「分享管理」可查看全部账号的分享链接并撤销，也可以在查看某个会话时直接生成 1 / 7 / 30 天有效的分享链接。</li>
            <li><strong>回答反馈</strong>：集中查看用户在对话里点的「有用 / 没用」。每条记录显示：好评或点踩徽标、问题、<strong>提交人用户名与角色</strong>、时间、点踩理由、建议列表或回答摘要、追踪码。</li>
            <li>支持按「全部 / 好评 / 点踩」筛选，粘贴追踪码或问题片段搜索，点追踪码直接复制。</li>
            <li>可对每条反馈做人工标注：<strong>建议质量</strong>（可执行 / 太空泛 / 不适用）、<strong>是否照做</strong>（已照做 / 没照做）、<strong>实际效果</strong>（变好 / 持平 / 变差），并统计「建议可执行率」。</li>
            <li>好评建议会作为正例（取 3 条）、点踩建议会作为负例（取 5 条）回流到后续报告生成；也可删除单条反馈或一键「清空点踩」。</li>
            <li><strong>回答质量看板</strong>：按最近 7 / 14 / 30 天汇总好评率、点踩率、耗时 P50 / P95、模板降级率、SQL 重试率、结果缓存命中率与节点平均耗时；点踩原因自动归类为「数字/结论不对、答非所问、太长/啰嗦、建议空泛、模板感、响应太慢」等。</li>
            <li><strong>追问推荐点击</strong>：用户在回答下方点推荐追问会记录点击；看板展示总点击、每轮平均次数与热门追问标签，系统会把点击率更高的追问标签优先排到前面。</li>
            <li><strong>一键生成评测用例</strong>：每条反馈卡片或质量看板的「最近点踩样例」都有「生成评测用例」按钮，弹窗自动填入建议类型与断言，可手动修改后保存；相同问题自动去重更新。保存的用例会进入「评估报告 → 评测用例库」，下次运行评估脚本时参与回归验证。</li>
            <li><strong>追踪码耗时弹窗</strong>：点「查看耗时」可看该轮各节点耗时；如果单轮 ≥ 8 秒或单个节点 ≥ 5 秒，弹窗顶部会显示慢点提示，指出最耗时节点、占比和对应优化建议。</li>
          </ul>
        </section>

        <!-- 10. 积分与通知 -->
        <section id="manual-points" class="manual-section">
          <h2>10. 积分、用量与通知</h2>
          <h3>积分规则</h3>
          <ul>
            <li>计费换算：<strong>1 积分 = 10,000 tokens</strong>（100 万 tokens = 100 积分）；不同模型可按「计费权重」折算。</li>
            <li>新用户注册赠送积分（默认 10 积分）；积分不足或为零时，AI 对话会被拦截并提示「积分不足」，请联系超级管理员分配。</li>
            <li><strong>超级管理员</strong>不限额度，但用量照常记录，方便核对；普通用户与管理员按实际消耗扣减积分。</li>
            <li>每次对话会先预扣、结束后按实际 token 多退少补，明细可在「个人设置 → 账号与积分」查看最近流水。</li>
          </ul>
          <h3>顶栏与通知</h3>
          <ul>
            <li><strong>⚡ LLM 用量</strong>：显示今日 token 用量；普通用户/管理员只统计本人消耗，超级管理员统计全站；悬停查看近 7 天每日明细。</li>
            <li><strong>通知铃铛</strong>：定时任务完成、失败、系统提醒会进入通知列表，红点数字表示未读数；可点击单条标为已读、删除，或全部已读/清空。</li>
            <li><strong>服务状态</strong>：绿色「服务正常」表示后端与模型可用；变灰/变红时悬停查看具体是数据库、模型还是视觉模型不可用。</li>
          </ul>
        </section>

        <!-- 11. 常见问题 -->
        <section id="manual-faq" class="manual-section">
          <h2>11. 常见问题</h2>
          <div class="manual-faq">
            <div class="manual-faq-item">
              <strong>为什么 AI 说只读取了前 1000 行？</strong>
              <p>为了控制上下文长度，表格默认读取前 1000 行。直接在对话里回复「读取全部」「读取 3000 行」或「读取 1001-2000 行」即可扩大读取范围；需要全量精确 SQL 聚合时，让管理员在「数据源」导入原表。</p>
            </div>
            <div class="manual-faq-item">
              <strong>我在对话里点了踩，在哪里看？</strong>
              <p>管理员进入「设置 → 对话与反馈 → 回答反馈」即可看到记录，包含提交人用户名与角色、点踩理由、问题与追踪码；填写原因弹窗点「不填原因」也会照样记录点踩。</p>
            </div>
            <div class="manual-faq-item">
              <strong>为什么我看不到某些菜单？</strong>
              <p>菜单按角色权限显示：评估报告、知识库、对话与反馈需要管理员及以上；AI 与数据、用户与积分仅超级管理员可见。普通用户可以使用智能问数、上传附件分析、数据看板、定时任务、技能、回收站与个人设置。</p>
            </div>
            <div class="manual-faq-item">
              <strong>积分用完了怎么办？</strong>
              <p>联系超级管理员在「用户与积分 → 用户管理」中为你的账号分配积分。分配后重新打开「账号与积分」页或刷新页面即可看到最新余额。</p>
            </div>
            <div class="manual-faq-item">
              <strong>忘记密码或账号被锁定？</strong>
              <p>连续输错 5 次会锁定 5 分钟，之后每次输错锁定 10 分钟；忘记密码请让超级管理员在「用户管理」中重置密码。</p>
            </div>
            <div class="manual-faq-item">
              <strong>回答不准确或有疑问怎么办？</strong>
              <p>先复制该条回答的追踪码，在对话下点「没用」写清原因，然后把这反馈给管理员；管理员可在「回答反馈」和「全部会话」里按追踪码定位完整上下文。</p>
            </div>
            <div class="manual-faq-item">
              <strong>上传截图后提示视觉模型不可用？</strong>
              <p>截图分析需要视觉模型：请超级管理员在「设置 → AI 与数据 → AI 模型」中配置视觉模型并测试通过；图片解析会消耗积分，且需账户有可用余额。</p>
            </div>
            <div class="manual-faq-item">
              <strong>上传视频后提示未配置视频读取模型？</strong>
              <p>视频识别需要在「设置 → AI 模型配置 → 模型角色 → 视频读取模型」中选择一条支持图片输入的模型配置（留空时沿用视觉模型 / 主模型）；视频仅支持 2 分钟以内的本地文件，解析会消耗积分。</p>
            </div>
            <div class="manual-faq-item">
              <strong>换浏览器后需要重新登录吗？</strong>
              <p>登录态保存在当前浏览器的 Cookie 中，默认 30 天有效且每 7 天自动续期；更换浏览器或清除浏览器数据后需要重新登录。</p>
            </div>
          </div>
        </section>

        <footer class="manual-footer">
          <span>Ad Agent 系统使用手册</span>
          <span>如需进一步帮助，请联系系统管理员或超级管理员。</span>
        </footer>
      </article>
    </div>
  </div>
</template>

<style scoped>
.manual-view {
  scroll-behavior: smooth;
}

.manual-layout {
  display: grid;
  grid-template-columns: 230px minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}

.manual-toc {
  position: sticky;
  top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 14px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.manual-toc-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.manual-toc-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 9px;
  color: #fff;
  background: linear-gradient(135deg, #4f6ef7, #7c3aed);
}

.manual-toc-head strong {
  display: block;
  font-size: 13.5px;
  color: var(--text);
}

.manual-toc-head span:not(.manual-toc-icon) {
  font-size: 11px;
  color: var(--muted);
}

.manual-toc-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.manual-toc-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: none;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text);
  transition: background 0.15s ease, color 0.15s ease;
}

.manual-toc-item:hover {
  background: var(--hover-bg, rgba(31, 35, 40, 0.05));
}

.manual-toc-item.active {
  background: rgba(79, 110, 247, 0.1);
  color: var(--brand, #2563eb);
}

.toc-index {
  flex: none;
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
}

.manual-toc-item.active .toc-index {
  color: var(--brand, #2563eb);
}

.toc-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.toc-text strong {
  font-size: 12.5px;
  font-weight: 550;
}

.toc-text small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10.5px;
  color: var(--muted);
}

.manual-top-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 30px;
  margin-top: 4px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
  transition: color 0.15s ease, border-color 0.15s ease;
}

.manual-top-btn:hover {
  color: var(--brand, #2563eb);
  border-color: rgba(79, 110, 247, 0.4);
}

.manual-article {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.manual-hero {
  padding: 28px 30px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background:
    radial-gradient(600px 160px at 100% 0%, rgba(79, 110, 247, 0.14), transparent 70%),
    var(--panel);
}

.manual-hero-badge {
  display: inline-block;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: var(--brand, #2563eb);
  background: rgba(79, 110, 247, 0.12);
}

.manual-hero h1 {
  margin: 12px 0 8px;
  font-size: 26px;
  line-height: 1.3;
  color: var(--text);
}

.manual-hero p {
  margin: 0;
  max-width: 720px;
  font-size: 13.5px;
  line-height: 1.8;
  color: var(--text-secondary, #57606a);
}

.manual-hero-note {
  font-size: 11.5px;
  color: var(--muted);
}

.manual-hero-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 14px;
}

.manual-hero-tags span {
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--text-secondary, #57606a);
  background: var(--surface-2, rgba(127, 127, 127, 0.08));
}

.manual-hero-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 16px;
}

.manual-tour-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 12px;
  border: 1px solid color-mix(in srgb, var(--brand) 36%, var(--border));
  border-radius: 8px;
  background: color-mix(in srgb, var(--brand) 9%, var(--panel));
  color: var(--brand);
  font: inherit;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition: background 0.15s ease, transform 0.15s ease;
}

.manual-tour-btn:hover {
  background: color-mix(in srgb, var(--brand) 15%, var(--panel));
  transform: translateY(-1px);
}

.manual-tour-btn:active {
  transform: translateY(0);
}

.manual-tour-btn:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.manual-hero-action-hint {
  color: var(--muted);
  font-size: 11.5px;
}

.manual-section {
  padding: 24px 28px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
  scroll-margin-top: 18px;
}

.manual-section h2 {
  margin: 0 0 14px;
  font-size: 19px;
  color: var(--text);
}

.manual-section h3 {
  margin: 20px 0 8px;
  font-size: 14px;
  color: var(--text);
}

.manual-section p,
.manual-section li {
  font-size: 13px;
  line-height: 1.85;
  color: var(--text-secondary, #57606a);
}

.manual-section p {
  margin: 0 0 10px;
}

.manual-section ul,
.manual-section ol {
  margin: 0 0 12px;
  padding-left: 20px;
}

.manual-section li + li {
  margin-top: 4px;
}

.manual-section strong {
  color: var(--text);
}

.manual-tip {
  margin-top: 12px !important;
  padding: 10px 12px;
  border-left: 3px solid var(--brand, #2563eb);
  border-radius: 8px;
  background: rgba(79, 110, 247, 0.07);
  color: var(--text-secondary, #57606a);
}

.manual-figure {
  margin: 0 0 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
  background: var(--surface-2, rgba(127, 127, 127, 0.06));
}

.manual-figure img {
  display: block;
  width: 100%;
  height: auto;
}

.manual-figure figcaption {
  padding: 9px 12px;
  border-top: 1px solid var(--border);
  font-size: 11.5px;
  color: var(--muted);
  background: var(--panel);
}

.manual-table-wrap {
  overflow-x: auto;
  margin: 0 0 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
}

.manual-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.manual-table th,
.manual-table td {
  padding: 9px 12px;
  text-align: left;
  vertical-align: top;
  border-bottom: 1px solid var(--border);
  line-height: 1.65;
}

.manual-table th {
  font-weight: 600;
  color: var(--text);
  background: var(--surface-2, rgba(127, 127, 127, 0.06));
  white-space: nowrap;
}

.manual-table tr:last-child td {
  border-bottom: none;
}

.manual-table td {
  color: var(--text-secondary, #57606a);
}

.manual-faq {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.manual-faq-item {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-2, rgba(127, 127, 127, 0.05));
}

.manual-faq-item strong {
  display: block;
  margin-bottom: 5px;
  font-size: 13px;
}

.manual-faq-item p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.75;
}

.manual-footer {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 4px 20px;
  font-size: 11.5px;
  color: var(--muted);
}

@media (max-width: 1000px) {
  .manual-layout {
    grid-template-columns: 1fr;
  }

  .manual-toc {
    position: static;
  }

  .manual-toc-list {
    flex-direction: row;
    overflow-x: auto;
    padding-bottom: 4px;
  }

  .manual-toc-item {
    width: auto;
    flex: none;
    padding: 6px 10px;
  }

  .toc-text small {
    display: none;
  }

  .manual-faq {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .manual-section {
    padding: 18px 16px;
  }

  .manual-hero {
    padding: 20px 18px;
  }

  .manual-hero h1 {
    font-size: 21px;
  }

  .manual-footer {
    flex-direction: column;
  }
}
</style>