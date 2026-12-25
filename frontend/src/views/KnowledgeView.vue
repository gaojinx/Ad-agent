<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import {
  Check,
  Delete,
  MagicStick,
  Operation,
  Reading,
  Refresh,
  Search,
  VideoPause,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  applyKnowledgeConsolidation,
  approvePendingKnowledge,
  cancelKnowledgeWebLearn,
  deleteAutoKnowledge,
  setKnowledgeEnabled,
  getKnowledge,
  getKnowledgeWebLearnStatus,
  getPendingKnowledge,
  previewKnowledgeConsolidation,
  rejectPendingKnowledge,
  runKnowledgeWebLearn,
  setKnowledgeWebLearnMode,
} from '@/api'
import type {
  KnowledgeConsolidatePlan,
  KnowledgeItem,
  KnowledgeWebLearnStatus,
  PendingKnowledgeItem,
} from '@/api/types'
import AsyncState from '@/components/common/AsyncState.vue'

const loading = ref(false)
const loaded = ref(false)
const loadError = ref('')
let loadSeq = 0
const saving = ref('')
const keyword = ref('')
const pending = ref<PendingKnowledgeItem[]>([])
const active = ref<KnowledgeItem[]>([])
const route = useRoute()
const detailVisible = ref(false)
const detail = ref<PendingKnowledgeItem | null>(null)

/** 页面内批量模式（不弹窗）；bulkBusy：all=一键通过，approve/reject=批量通过/丢弃所选 */
const batchMode = ref(false)
const batchSelected = ref<Record<string, boolean>>({})
const bulkBusy = ref<'' | 'all' | 'approve' | 'reject'>('')
const bulkDone = ref(0)
const bulkTotal = ref(0)

const kw = computed(() => keyword.value.trim().toLowerCase())

const filteredPending = computed(() => {
  if (!kw.value) return pending.value
  return pending.value.filter((item) =>
    [item.title, item.name, item.summary, item.body, ...item.keywords].some((field) =>
      field.toLowerCase().includes(kw.value),
    ),
  )
})

const filteredActive = computed(() => {
  if (!kw.value) return active.value
  return active.value.filter((item) =>
    [item.title, item.name, item.summary, ...item.keywords].some((field) =>
      field.toLowerCase().includes(kw.value),
    ),
  )
})

const autoActive = computed(() => active.value.filter((item) => item.auto))

/** AI 整合：先预览方案（不落盘），用户确认后再应用 */
const consolidateBusy = ref(false)
const applyingConsolidate = ref(false)
const consolidateVisible = ref(false)
const consolidatePlan = ref<KnowledgeConsolidatePlan | null>(null)
/** AI 整合进行中（生成方案或应用方案）：期间禁止通过/删除等写操作，避免与整合读写冲突 */
const consolidateLocked = computed(() => consolidateBusy.value || applyingConsolidate.value)

/** AI 外部学习：AI 自动检索网站并筛选较新的新媒体电商行业知识；每 7 天 1 次、每月 3 次 */
const webLearnBusy = ref(false)
const webLearnPausing = ref(false)
const webModeBusy = ref(false)
const webLearnStatus = ref<KnowledgeWebLearnStatus | null>(null)
let webLearnPollTimer: number | undefined
const webLearnRunning = computed(
  () => webLearnBusy.value || Boolean(webLearnStatus.value?.running),
)
const webLearnCancelling = computed(
  () => webLearnPausing.value || Boolean(webLearnStatus.value?.cancelling),
)
const webLearnDisabled = computed(
  () =>
    webLearnRunning.value ||
    webLearnStatus.value?.ready === false ||
    !webLearnStatus.value?.can_learn ||
    Boolean(bulkBusy.value) ||
    consolidateLocked.value,
)
const webModeDisabled = computed(
  () =>
    !webLearnStatus.value ||
    webLearnRunning.value ||
    webModeBusy.value ||
    consolidateLocked.value,
)
const webLearnModeHint = computed(() => {
  if (webLearnStatus.value?.online) {
    return '联网已开启：AI 先规划检索词，再通过联网搜索获取新媒体电商外部资料（需要联网检索总开关和搜索 Key）'
  }
  return '联网已关闭：AI 凭自身知识推荐新媒体电商相关的 GitHub 项目或文章链接，再读取链接正文学习'
})
function formatWebLearnDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  const minutes = Math.floor(total / 60)
  const rest = total % 60
  return minutes ? `${minutes} 分 ${rest} 秒` : `${rest} 秒`
}
const webLearnHint = computed(() => {
  if (webLearnRunning.value) {
    const limit = Math.round((webLearnStatus.value?.limit_seconds ?? 3600) / 60)
    const elapsed = formatWebLearnDuration(webLearnStatus.value?.elapsed_seconds ?? 0)
    return `AI 正在获取外部资料并整理知识（已用 ${elapsed} / 最长 ${limit} 分钟），可点击「暂停」打断；本次点击已消耗 1 次额度，暂停不退回`
  }
  if (consolidateLocked.value) return 'AI 整合进行中，请等待完成后再使用 AI 学习'
  const current = webLearnStatus.value
  if (!current) return '正在读取 AI 学习额度…'
  if (current.ready === false) return current.setup_hint || current.reason || '请先完成配置'
  if (!current.can_learn) return current.reason || '当前暂不可使用 AI 学习'
  if (current.online) {
    const core =
      '联网方式：AI 先规划检索词，通过联网搜索获取较新的新媒体电商资料并提炼为已启用知识，学习完成后会立即用于后续 AI 回答引用；每 7 天最多 1 次，每月最多 3 次，单次最长 1 小时'
    return core + webLearnLastSuffix(current)
  }
  const core =
    'AI 能力方式：AI 凭自身知识推荐新媒体电商相关的 GitHub 项目或文章链接，并实际阅读链接正文提炼较新知识，自动加入已启用知识库并用于后续 AI 回答引用；每 7 天最多 1 次，每月最多 3 次，单次最长 1 小时'
  return core + webLearnLastSuffix(current)
})

function webLearnLastSuffix(current: KnowledgeWebLearnStatus): string {
  const last = current.last_result
  if (!last?.at) return ''
  const at = last.at.replace('T', ' ').slice(0, 16)
  const detail = last.message || (last.learned ? `新增 ${last.learned} 条` : '无新增')
  return `。上次学习 ${at}：${detail}`
}
const webLearnPauseHint = computed(
  () => '立即暂停本次 AI 学习；点击时已消耗的 1 次额度不退回，单次运行满 1 小时也会自动强制暂停',
)
const webLearnQuotaText = computed(() => {
  const current = webLearnStatus.value
  if (!current) return ''
  if (webLearnRunning.value) {
    return webLearnCancelling.value ? '正在暂停…' : 'AI 学习中 · 次数已消耗'
  }
  if (current.ready === false) return current.online ? '需配置联网检索' : '需先配置模型'
  if (current.can_learn) return `本月剩余 ${current.monthly_remaining}/${current.monthly_limit} 次`
  return current.next_available_text ? `下次可用 ${current.next_available_text}` : ''
})

async function toggleWebLearnOnline(value: boolean | string | number): Promise<void> {
  const next = Boolean(value)
  if (webModeDisabled.value) return
  if (Boolean(webLearnStatus.value?.online) === next) return
  webModeBusy.value = true
  try {
    const updated = await setKnowledgeWebLearnMode(next)
    webLearnStatus.value = updated
    if (next && updated.web_search_ready === false) {
      ElMessage.warning(updated.setup_hint || '联网检索尚未配置，请到设置中开启联网检索并配置搜索 Key，或关闭联网开关')
    } else {
      ElMessage.success(
        next ? '已开启联网学习：AI 将通过联网搜索获取外部资料' : '已关闭联网学习：AI 将凭自身知识推荐链接并阅读',
      )
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '切换联网方式失败')
    await loadWebLearnStatus()
  } finally {
    webModeBusy.value = false
  }
}
const consolidateChangedItems = computed(
  () => (consolidatePlan.value?.items ?? []).filter((item) => item.changed),
)
const consolidateKeptItems = computed(
  () => (consolidatePlan.value?.items ?? []).filter((item) => !item.changed),
)
const consolidateKeptTitles = computed(() =>
  consolidateKeptItems.value.map((item) => item.title).join('、'),
)

const selectedNames = computed(() =>
  pending.value.filter((item) => batchSelected.value[item.name]).map((item) => item.name),
)
const batchAllSelected = computed(
  () => pending.value.length > 0 && selectedNames.value.length === pending.value.length,
)
const batchIndeterminate = computed(
  () => selectedNames.value.length > 0 && selectedNames.value.length < pending.value.length,
)

function formatTime(value: string): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

function notifyPendingChanged(): void {
  window.dispatchEvent(new Event('knowledge-pending-changed'))
}

function openDetail(item: PendingKnowledgeItem): void {
  detail.value = item
  detailVisible.value = true
}

/** 全局搜索跳转（M12）：?name=<知识名> 打开待审核详情，或过滤定位到已启用条目 */
function focusFromQuery(): void {
  const name = typeof route.query.name === 'string' ? route.query.name : ''
  if (!name) return
  const pendingItem = pending.value.find((item) => item.name === name)
  if (pendingItem) {
    openDetail(pendingItem)
    return
  }
  const activeItem = active.value.find((item) => item.name === name)
  if (activeItem) {
    keyword.value = activeItem.title
    const row = document.querySelector<HTMLElement>(`.knowledge-row[data-name="${CSS.escape(name)}"]`)
    row?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const [pendingResult, activeResult] = await Promise.all([getPendingKnowledge(), getKnowledge()])
    if (seq !== loadSeq) return
    pending.value = pendingResult.items
    active.value = activeResult.items
    loaded.value = true
  } catch (error) {
    if (seq !== loadSeq) return
    loadError.value = error instanceof Error ? error.message : '知识库加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function approve(item: PendingKnowledgeItem): Promise<void> {
  if (consolidateLocked.value) {
    ElMessage.warning('AI 整合进行中，请等待整合完成后再通过')
    return
  }
  saving.value = item.name
  try {
    await approvePendingKnowledge(item.name)
    ElMessage.success(`已通过「${item.title}」，后续问答可引用`)
    detailVisible.value = false
    await load()
    notifyPendingChanged()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '审核失败')
  } finally {
    saving.value = ''
  }
}

async function reject(item: PendingKnowledgeItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `丢弃「${item.title}」？丢弃后不会进入知识库，也不参与后续问答。`,
      '丢弃待审核知识',
      { type: 'warning', confirmButtonText: '丢弃', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  saving.value = item.name
  try {
    await rejectPendingKnowledge(item.name)
    ElMessage.success('已丢弃')
    detailVisible.value = false
    await load()
    notifyPendingChanged()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '丢弃失败')
  } finally {
    saving.value = ''
  }
}

interface BulkStep {
  name: string
  title: string
  action: 'approve' | 'reject'
}

/** 逐条串行调用现有单条接口，失败不中断，最后统一汇总提示 */
async function runBulk(plan: BulkStep[]): Promise<void> {
  let approved = 0
  let rejected = 0
  const failed: string[] = []
  bulkDone.value = 0
  bulkTotal.value = plan.length
  for (const step of plan) {
    try {
      if (step.action === 'reject') {
        await rejectPendingKnowledge(step.name)
        rejected += 1
      } else {
        await approvePendingKnowledge(step.name)
        approved += 1
      }
    } catch (error) {
      failed.push(`${step.title}（${error instanceof Error ? error.message : '处理失败'}）`)
    } finally {
      bulkDone.value += 1
    }
  }
  detailVisible.value = false
  await load()
  if (approved || rejected) notifyPendingChanged()
  const done = [approved ? `通过 ${approved} 条` : '', rejected ? `丢弃 ${rejected} 条` : '']
    .filter(Boolean)
    .join('，')
  if (failed.length) {
    const detailText = failed.slice(0, 3).join('；') + (failed.length > 3 ? ' 等' : '')
    ElMessage.warning(`${done ? `${done}；` : ''}${failed.length} 条失败：${detailText}`)
  } else if (done) {
    ElMessage.success(`批量处理完成：${done}`)
  }
}

function enterBatch(): void {
  if (!pending.value.length || bulkBusy.value || consolidateLocked.value) return
  // 进入批量模式时清空搜索词，保证全选范围与页面看到的列表一致
  keyword.value = ''
  batchSelected.value = {}
  batchMode.value = true
  detailVisible.value = false
}

function exitBatch(): void {
  if (bulkBusy.value) return
  batchMode.value = false
  batchSelected.value = {}
}

function toggleBatchAll(value: boolean | string | number): void {
  const checked = Boolean(value)
  const selected: Record<string, boolean> = {}
  for (const item of pending.value) selected[item.name] = checked
  batchSelected.value = selected
}

function toggleBatchItem(name: string, value: boolean | string | number): void {
  batchSelected.value = { ...batchSelected.value, [name]: Boolean(value) }
}

/** 摘要纯文本化：剥离开头的列表符号、井号与加粗标记，列表阅读更干净 */
function cleanSummary(raw: string): string {
  return String(raw || '')
    .replace(/^\s*(?:[-*•]\s+|#{1,6}\s*)/, '')
    .replace(/\*\*/g, '')
    .replace(/\s+[-–—]\s+/g, '；')
    .replace(/\s+/g, ' ')
    .trim()
}

/** 批量模式下点击整行也能勾选/取消（行内按钮、复选框自身不重复触发） */
function onPendingRowClick(item: PendingKnowledgeItem, event: MouseEvent): void {
  if (!batchMode.value || bulkBusy.value || saving.value) return
  const target = event.target as HTMLElement | null
  if (target?.closest('button, a, .el-checkbox, .el-tag')) return
  toggleBatchItem(item.name, !batchSelected.value[item.name])
}

function selectedPlan(action: 'approve' | 'reject'): BulkStep[] {
  return pending.value
    .filter((item) => batchSelected.value[item.name])
    .map((item) => ({ name: item.name, title: item.title, action }))
}

async function runBatchPlan(plan: BulkStep[], mode: 'approve' | 'reject'): Promise<void> {
  if (!plan.length) return
  bulkBusy.value = mode
  try {
    await runBulk(plan)
  } finally {
    bulkBusy.value = ''
    bulkDone.value = 0
    bulkTotal.value = 0
    batchMode.value = false
    batchSelected.value = {}
  }
}

async function approveSelected(): Promise<void> {
  if (bulkBusy.value || saving.value || consolidateLocked.value) {
    if (consolidateLocked.value) ElMessage.warning('AI 整合进行中，请等待整合完成后再通过')
    return
  }
  await runBatchPlan(selectedPlan('approve'), 'approve')
}

async function rejectSelected(): Promise<void> {
  if (bulkBusy.value || saving.value) return
  const count = selectedNames.value.length
  if (!count) return
  try {
    await ElMessageBox.confirm(
      `将丢弃所选 ${count} 条待审核知识，丢弃后不会进入知识库，也不参与后续问答。`,
      '丢弃所选',
      { type: 'warning', confirmButtonText: `丢弃所选（${count} 条）`, cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await runBatchPlan(selectedPlan('reject'), 'reject')
}

async function approveAll(): Promise<void> {
  if (bulkBusy.value || !pending.value.length) return
  if (consolidateLocked.value) {
    ElMessage.warning('AI 整合进行中，请等待整合完成后再通过')
    return
  }
  const total = pending.value.length
  try {
    await ElMessageBox.confirm(
      `将直接通过全部 ${total} 条待审核知识，通过后立即进入检索并参与后续问答引用。`,
      '一键通过',
      { type: 'warning', confirmButtonText: `全部通过（${total} 条）`, cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  // 确认期间列表可能已刷新，按确认后的最新列表生成计划
  const plan: BulkStep[] = pending.value.map((item) => ({
    name: item.name,
    title: item.title,
    action: 'approve',
  }))
  if (!plan.length) return
  bulkBusy.value = 'all'
  try {
    await runBulk(plan)
  } finally {
    bulkBusy.value = ''
    bulkDone.value = 0
    bulkTotal.value = 0
  }
}

async function toggleAutoKnowledge(item: KnowledgeItem): Promise<void> {
  if (saving.value || consolidateLocked.value) return
  const next = item.enabled === false
  saving.value = item.name
  try {
    await setKnowledgeEnabled(item.name, next)
    item.enabled = next
    ElMessage.success(next ? `已启用「${item.title}」，将参与问答引用` : `已停用「${item.title}」，不再参与问答引用`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '操作失败')
  } finally {
    saving.value = ''
  }
}

async function removeAuto(item: KnowledgeItem): Promise<void> {
  if (consolidateLocked.value) {
    ElMessage.warning('AI 整合进行中，请等待整合完成后再删除')
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除自动学习知识「${item.title}」？删除后不再参与报告引用。`,
      '删除自动知识',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  saving.value = item.name
  try {
    await deleteAutoKnowledge(item.name)
    ElMessage.success('已删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  } finally {
    saving.value = ''
  }
}

function stopWebLearnPolling(): void {
  if (webLearnPollTimer !== undefined) {
    window.clearInterval(webLearnPollTimer)
    webLearnPollTimer = undefined
  }
}

function startWebLearnPolling(): void {
  if (webLearnPollTimer !== undefined) return
  webLearnPollTimer = window.setInterval(() => {
    if (!webLearnRunning.value) {
      stopWebLearnPolling()
      return
    }
    void loadWebLearnStatus()
  }, 3000)
}

async function loadWebLearnStatus(): Promise<void> {
  try {
    webLearnStatus.value = await getKnowledgeWebLearnStatus()
    if (webLearnStatus.value.running) {
      startWebLearnPolling()
    } else {
      stopWebLearnPolling()
    }
  } catch {
    webLearnStatus.value = null
  }
}

async function pauseWebLearn(): Promise<void> {
  if (webLearnPausing.value) return
  if (!webLearnRunning.value) {
    ElMessage.info('当前没有正在进行的 AI 学习')
    await loadWebLearnStatus()
    return
  }
  webLearnPausing.value = true
  try {
    const result = await cancelKnowledgeWebLearn()
    if (result.status) webLearnStatus.value = result.status
    if (result.ok) {
      ElMessage.info(result.message || '已发出暂停请求，正在暂停 AI 学习…')
    } else {
      ElMessage.info(result.message || '当前没有正在进行的 AI 学习')
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '暂停 AI 学习失败')
  } finally {
    webLearnPausing.value = false
  }
}

async function runWebLearn(): Promise<void> {
  if (webLearnRunning.value || consolidateLocked.value || bulkBusy.value) return
  const current = webLearnStatus.value
  if (current && !current.can_learn) {
    ElMessage.warning(current.reason || '当前暂不可使用 AI 学习')
    return
  }
  webLearnBusy.value = true
  startWebLearnPolling()
  try {
    const result = await runKnowledgeWebLearn()
    if (result.quota) webLearnStatus.value = result.quota
    if (result.cancelled) {
      ElMessage.info(result.message || 'AI 学习已暂停，本次已消耗 1 次额度')
      return
    }
    if (result.learned > 0) {
      const pages = result.pages_read ? `（读取 ${result.pages_read} 个网页）` : ''
      const titles = result.items.map((item) => item.title).filter(Boolean)
      const titleText = titles.length
        ? `：${titles.slice(0, 2).join('、')}${titles.length > 2 ? ' 等' : ''}`
        : ''
      ElMessage.success({
        message: `AI 学习完成：新增 ${result.learned} 条已启用知识${titleText}${pages}，后续 AI 回答会自动引用`,
        duration: 6000,
      })
    } else {
      ElMessage.info(result.message || 'AI 学习完成：本轮未发现可新增的知识')
    }
    await load()
    notifyPendingChanged()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'AI 学习失败')
  } finally {
    webLearnBusy.value = false
    webLearnPausing.value = false
    stopWebLearnPolling()
    await loadWebLearnStatus()
  }
}

async function openConsolidate(): Promise<void> {
  if (
    consolidateBusy.value ||
    applyingConsolidate.value ||
    bulkBusy.value ||
    saving.value ||
    webLearnRunning.value
  ) {
    return
  }
  consolidateBusy.value = true
  try {
    consolidatePlan.value = await previewKnowledgeConsolidation()
    consolidateVisible.value = true
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'AI 整合失败')
  } finally {
    consolidateBusy.value = false
  }
}

async function applyConsolidate(): Promise<void> {
  const plan = consolidatePlan.value
  if (!plan || !plan.changed || applyingConsolidate.value) return
  applyingConsolidate.value = true
  try {
    const result = await applyKnowledgeConsolidation(
      plan.items.map(({ name, title, keywords, body, source_names }) => ({
        name,
        title,
        keywords,
        body,
        source_names,
      })),
    )
    consolidateVisible.value = false
    consolidatePlan.value = null
    const parts = [`自动知识 ${result.before_count} → ${result.after_count} 条`]
    if (result.updated.length) parts.push(`优化 ${result.updated.length} 条`)
    if (result.removed.length) parts.push(`删除 ${result.removed.length} 条冗余`)
    ElMessage.success(`AI 整合完成：${parts.join('，')}`)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '应用整合失败')
  } finally {
    applyingConsolidate.value = false
  }
}

function closeConsolidate(): void {
  if (applyingConsolidate.value) return
  consolidateVisible.value = false
}

onMounted(() => {
  void load().then(() => focusFromQuery())
  void loadWebLearnStatus()
})

onBeforeUnmount(() => {
  stopWebLearnPolling()
})
</script>

<template>
  <div class="settings-view knowledge-view" v-loading="loading && loaded">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>知识库</h1>
          <p v-if="loaded">
            待审核 {{ pending.length }} · 已启用 {{ active.length }} ·
            知识库是「行业解读知识」（报告阶段注入参考）；取数/分析套路请到技能维护
          </p>
          <p v-else-if="loadError">知识库加载失败</p>
          <p v-else>正在加载知识库…</p>
        </div>
        <div class="page-actions">
          <el-button :loading="loading" @click="load">
            <el-icon><Refresh /></el-icon>刷新
          </el-button>
        </div>
      </header>

      <div v-if="loading && !loaded" class="list-panel">
        <AsyncState variant="loading" title="正在加载知识库…" />
      </div>
      <div v-else-if="loadError && !loaded" class="list-panel">
        <AsyncState
          variant="error"
          title="知识库加载失败"
          :description="loadError"
          @retry="load"
        />
      </div>
      <template v-else>
        <AsyncState
          v-if="loadError"
          inline
          variant="error"
          title="刷新失败，显示的是上次加载的知识库"
          :description="loadError"
          @retry="load"
        />
        <div class="list-toolbar">
          <el-input v-model="keyword" clearable placeholder="搜索标题、关键词或正文" class="list-search">
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <span class="knowledge-count">自动知识 {{ autoActive.length }} 条</span>
        </div>

        <section class="knowledge-section">
        <div class="knowledge-section-head">
          <div>
            <h2>待审核</h2>
            <p>
              {{ batchMode ? '勾选条目后选择「通过所选」或「丢弃所选」，未勾选的保持不变。' : '对话沉淀的知识审核通过才进入检索；丢弃不可恢复。AI 学习获取的知识会自动启用，不在此处。' }}
            </p>
          </div>
          <div class="knowledge-pending-actions">
            <template v-if="batchMode">
              <el-checkbox
                :model-value="batchAllSelected"
                :indeterminate="batchIndeterminate"
                :disabled="Boolean(bulkBusy) || !pending.length"
                class="knowledge-batch-all"
                @change="toggleBatchAll"
              >
                全选（{{ selectedNames.length }}/{{ pending.length }}）
              </el-checkbox>
              <el-button
                size="small"
                type="primary"
                class="knowledge-batch-btn"
                :loading="bulkBusy === 'approve'"
                :disabled="!selectedNames.length || Boolean(bulkBusy) || Boolean(saving) || consolidateLocked"
                @click="approveSelected"
              >
                <el-icon><Check /></el-icon>通过所选<span class="knowledge-btn-count">{{ selectedNames.length }}</span>
              </el-button>
              <el-button
                size="small"
                type="danger"
                plain
                class="knowledge-batch-btn"
                :loading="bulkBusy === 'reject'"
                :disabled="!selectedNames.length || Boolean(bulkBusy) || Boolean(saving)"
                @click="rejectSelected"
              >
                <el-icon><Delete /></el-icon>丢弃所选<span class="knowledge-btn-count">{{ selectedNames.length }}</span>
              </el-button>
              <el-button
                size="small"
                text
                class="knowledge-batch-cancel"
                :disabled="Boolean(bulkBusy)"
                @click="exitBatch"
              >
                取消
              </el-button>
            </template>
            <template v-else-if="pending.length">
              <el-button
                size="small"
                :icon="Operation"
                :disabled="Boolean(bulkBusy) || consolidateLocked"
                @click="enterBatch"
              >
                批量处理
              </el-button>
              <el-button
                size="small"
                type="primary"
                :loading="bulkBusy === 'all'"
                :disabled="Boolean(bulkBusy) || consolidateLocked"
                @click="approveAll"
              >
                <el-icon><Check /></el-icon>一键通过
              </el-button>
            </template>
            <el-tag
              :type="pending.length || bulkBusy ? 'warning' : 'info'"
              effect="plain"
              round
              class="knowledge-pending-tag"
            >
              <template v-if="bulkBusy">处理中 {{ bulkDone }}/{{ bulkTotal }}</template>
              <template v-else>{{ pending.length ? `${pending.length} 条待处理` : '暂无待审核' }}</template>
            </el-tag>
          </div>
        </div>

        <div class="list-panel" :class="{ 'is-empty': !filteredPending.length }">
          <div class="list-panel-scroll">
            <div v-if="filteredPending.length" class="list-head knowledge-head">
              <span>知识条目</span>
              <span>关键词</span>
              <span>来源时间</span>
              <span>操作</span>
            </div>

            <div
              v-for="item in filteredPending"
              :key="item.name"
              class="list-row knowledge-row"
              :class="{
                'is-batch': batchMode,
                'is-selected': batchMode && Boolean(batchSelected[item.name]),
              }"
              @click="onPendingRowClick(item, $event)"
            >
              <div class="list-cell knowledge-main">
                <div class="list-cell-strong">
                  <el-checkbox
                    v-if="batchMode"
                    class="knowledge-row-check"
                    :model-value="Boolean(batchSelected[item.name])"
                    :disabled="Boolean(bulkBusy) || saving === item.name"
                    :aria-label="`选择 ${item.title}`"
                    @change="toggleBatchItem(item.name, $event)"
                  />
                  <span class="knowledge-row-title">{{ item.title }}</span>
                  <el-tag size="small" type="warning" effect="plain" round>待审核</el-tag>
                </div>
                <div class="list-cell-sub knowledge-summary">{{ cleanSummary(item.summary) }}</div>
              </div>
              <div class="list-cell knowledge-keywords">
                <el-tag v-for="word in item.keywords" :key="`${item.name}-${word}`" size="small" effect="plain" round>
                  {{ word }}
                </el-tag>
              </div>
              <div class="list-cell knowledge-time" data-label="来源时间">{{ formatTime(item.created_at) }}</div>
              <div class="list-cell list-actions knowledge-actions">
                <button class="row-action" type="button" @click="openDetail(item)">查看</button>
                <button
                  class="row-action pill"
                  type="button"
                  :disabled="saving === item.name || Boolean(bulkBusy) || consolidateLocked"
                  @click="approve(item)"
                >
                  通过
                </button>
                <button
                  class="row-action danger"
                  type="button"
                  :disabled="saving === item.name || Boolean(bulkBusy)"
                  @click="reject(item)"
                >
                  丢弃
                </button>
              </div>
            </div>

            <AsyncState
              v-if="!filteredPending.length"
              variant="empty"
              :title="pending.length ? '没有匹配的待审核知识' : '暂无待审核知识'"
              :description="
                pending.length
                  ? '换个关键词试试，或清空搜索框查看全部待审核知识。'
                  : '系统从对话中沉淀的待审核知识会出现在这里，通过后才会参与问答。'
              "
            />
          </div>
        </div>
      </section>

      <section class="knowledge-section">
        <div class="knowledge-section-head">
          <div>
            <h2>已启用</h2>
            <p>按问句关键词引用，最多 2 条；数据报告与通用问答都会引用。</p>
          </div>
          <div class="knowledge-pending-actions knowledge-active-actions">
            <span v-if="webLearnQuotaText" class="knowledge-web-learn-quota">{{ webLearnQuotaText }}</span>
            <el-tooltip
              :content="webLearnModeHint"
              placement="top"
              :show-after="0"
              :enterable="false"
              :hide-after="0"
            >
              <span class="knowledge-web-mode-box">
                <el-switch
                  :model-value="Boolean(webLearnStatus?.online)"
                  :loading="webModeBusy"
                  :disabled="webModeDisabled"
                  @change="toggleWebLearnOnline"
                />
                <span class="knowledge-web-mode-text">{{ webLearnStatus?.online ? '联网学习' : 'AI 能力学习' }}</span>
              </span>
            </el-tooltip>
            <el-tooltip
              :content="webLearnHint"
              placement="top"
              :show-after="0"
              :enterable="false"
              :hide-after="0"
            >
              <span class="knowledge-consolidate-wrap">
                <el-button
                  size="small"
                  :icon="Reading"
                  :loading="webLearnBusy"
                  :disabled="webLearnDisabled"
                  @click="runWebLearn"
                >
                  {{ webLearnRunning ? 'AI 学习中…' : 'AI 学习' }}
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip
              v-if="webLearnRunning"
              :content="webLearnPauseHint"
              placement="top"
              :show-after="0"
              :enterable="false"
              :hide-after="0"
            >
              <span class="knowledge-consolidate-wrap">
                <el-button
                  size="small"
                  type="warning"
                  :icon="VideoPause"
                  :loading="webLearnCancelling"
                  :disabled="webLearnCancelling"
                  @click="pauseWebLearn"
                >
                  {{ webLearnCancelling ? '正在暂停…' : '暂停' }}
                </el-button>
              </span>
            </el-tooltip>
            <el-tooltip
              :content="
                autoActive.length < 2
                  ? '自动知识不足 2 条，暂无需整合'
                  : '调用大模型合并重复、重叠的自动知识，减少冗余；内置知识不受影响，应用前先预览'
              "
              placement="top"
              :show-after="0"
              :enterable="false"
              :hide-after="0"
            >
              <span class="knowledge-consolidate-wrap">
                <el-button
                  size="small"
                  :loading="consolidateBusy"
                  :disabled="autoActive.length < 2 || Boolean(bulkBusy) || Boolean(saving) || webLearnRunning"
                  @click="openConsolidate"
                >
                  <el-icon><MagicStick /></el-icon>AI 整合
                </el-button>
              </span>
            </el-tooltip>
          </div>
        </div>

        <div class="list-panel" :class="{ 'is-empty': !filteredActive.length }">
          <div class="list-panel-scroll">
            <div v-if="filteredActive.length" class="list-head knowledge-head">
              <span>知识条目</span>
              <span>关键词</span>
              <span>类型</span>
              <span>操作</span>
            </div>

            <div
              v-for="item in filteredActive"
              :key="item.name"
              class="list-row knowledge-row"
              :data-name="item.name"
            >
              <div class="list-cell knowledge-main">
                <div class="list-cell-strong" :title="item.title">{{ item.title }}</div>
                <div class="list-cell-sub knowledge-summary">{{ cleanSummary(item.summary) }}</div>
              </div>
              <div class="list-cell knowledge-keywords">
                <el-tag v-for="word in item.keywords" :key="`${item.name}-${word}`" size="small" effect="plain" round>
                  {{ word }}
                </el-tag>
              </div>
              <div class="list-cell knowledge-type" data-label="类型">
                <el-tag v-if="item.auto" size="small" type="success" effect="plain" round>自动学习</el-tag>
                <span v-else class="knowledge-static">内置</span>
              </div>
              <div class="list-cell list-actions knowledge-actions">
                <button
                  v-if="item.auto"
                  class="row-action pill"
                  type="button"
                  :disabled="saving === item.name || consolidateLocked"
                  @click="toggleAutoKnowledge(item)"
                >
                  {{ item.enabled === false ? '启用' : '停用' }}
                </button>
                <button
                  v-if="item.auto"
                  class="row-action danger"
                  type="button"
                  :disabled="saving === item.name || consolidateLocked"
                  @click="removeAuto(item)"
                >
                  删除
                </button>
                <span v-else class="knowledge-static">不可删除</span>
              </div>
            </div>

            <AsyncState
              v-if="!filteredActive.length"
              variant="empty"
              :title="active.length ? '没有匹配的已启用知识' : '暂无已启用知识'"
              :description="
                active.length
                  ? '换个关键词试试，或清空搜索框查看全部已启用知识。'
                  : '通过待审核知识或自动学习后，这里会显示可被问答引用的内容。'
              "
            />
          </div>
        </div>
      </section>
      </template>
    </div>

    <el-drawer
      v-model="detailVisible"
      :title="detail?.title"
      size="min(560px, 100vw)"
      append-to-body
      destroy-on-close
    >
      <div v-if="detail" class="knowledge-detail">
        <div class="knowledge-detail-meta">
          <el-tag size="small" type="warning" effect="plain" round>待审核</el-tag>
          <span>{{ formatTime(detail.created_at) }}</span>
          <span>{{ detail.name }}</span>
        </div>
        <div class="knowledge-detail-keywords">
          <el-tag v-for="word in detail.keywords" :key="`detail-${word}`" size="small" effect="plain" round>
            {{ word }}
          </el-tag>
        </div>
        <div class="knowledge-detail-body">{{ detail.body }}</div>
        <div v-if="detail.sources.length" class="knowledge-sources">
          <h3>学习来源</h3>
          <p v-for="source in detail.sources" :key="source">{{ source }}</p>
        </div>
        <div class="knowledge-detail-actions">
          <el-button
            type="primary"
            :loading="saving === detail.name"
            :disabled="consolidateLocked"
            @click="approve(detail)"
          >
            通过并启用
          </el-button>
          <el-button :disabled="saving === detail.name" @click="reject(detail)">丢弃</el-button>
        </div>
      </div>
    </el-drawer>

    <el-dialog
      v-model="consolidateVisible"
      title="AI 整合自动知识"
      width="min(720px, calc(100vw - 24px))"
      align-center
      append-to-body
      destroy-on-close
      :close-on-click-modal="!applyingConsolidate"
      :close-on-press-escape="!applyingConsolidate"
      :show-close="!applyingConsolidate"
    >
      <div v-if="consolidatePlan" class="consolidate-panel">
        <div class="consolidate-summary">
          <template v-if="consolidatePlan.changed">
            <div class="consolidate-summary-main">
              自动知识 {{ consolidatePlan.before_count }} → {{ consolidatePlan.after_count }} 条
            </div>
            <div class="consolidate-summary-desc">
              合并 {{ consolidatePlan.merged_groups }} 组、优化 {{ consolidatePlan.updated_count }} 条{{ consolidatePlan.removed_count ? `、减少 ${consolidatePlan.removed_count} 条冗余` : '' }}；内置知识不受影响。
            </div>
          </template>
          <template v-else>
            <div class="consolidate-summary-main">未发现明显冗余</div>
            <div class="consolidate-summary-desc">
              当前 {{ consolidatePlan.before_count }} 条自动知识主题独立、表述已足够精简，暂无需整合。
            </div>
          </template>
        </div>

        <div v-if="consolidateChangedItems.length" class="consolidate-list">
          <div v-for="item in consolidateChangedItems" :key="item.name" class="consolidate-card">
            <div class="consolidate-card-head">
              <span class="consolidate-card-title">{{ item.title }}</span>
              <el-tag v-if="item.source_names.length > 1" size="small" effect="plain" round>
                合并 {{ item.source_names.length }} 条
              </el-tag>
              <el-tag v-else size="small" type="info" effect="plain" round>内容优化</el-tag>
            </div>
            <div class="consolidate-card-from">
              <template v-if="item.source_names.length > 1">
                合并自：{{ item.from_titles.map((title) => `「${title}」`).join('、') }}
              </template>
              <template v-else>改写自：「{{ item.from_titles[0] || item.title }}」</template>
            </div>
            <div class="consolidate-card-keywords">
              <el-tag
                v-for="word in item.keywords"
                :key="`consolidate-${item.name}-${word}`"
                size="small"
                effect="plain"
                round
              >
                {{ word }}
              </el-tag>
            </div>
            <div class="consolidate-card-body">{{ item.body }}</div>
          </div>
        </div>

        <div v-if="consolidatePlan.changed && consolidateKeptItems.length" class="consolidate-kept">
          保持不变 {{ consolidateKeptItems.length }} 条：{{ consolidateKeptTitles }}
        </div>
      </div>
      <template #footer>
        <div v-if="consolidatePlan" class="consolidate-footer">
          <span v-if="consolidatePlan.changed" class="consolidate-hint">
            应用后立即生效；原文件会自动备份，可随时恢复。
          </span>
          <el-button :disabled="applyingConsolidate" @click="closeConsolidate">
            {{ consolidatePlan.changed ? '取消' : '知道了' }}
          </el-button>
          <el-button
            v-if="consolidatePlan.changed"
            type="primary"
            :loading="applyingConsolidate"
            @click="applyConsolidate"
          >
            <el-icon><Check /></el-icon>应用整合
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.knowledge-view .list-toolbar {
  justify-content: space-between;
}

.knowledge-count {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.knowledge-section {
  margin-top: 16px;
}

.knowledge-web-mode-box {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 0 6px;
  height: 28px;
  border: 1px solid var(--border);
  border-radius: 999px;
}

.knowledge-web-mode-text {
  font-size: 12px;
  color: var(--text);
  white-space: nowrap;
}

.list-panel.is-empty :deep(.async-state) {
  padding: 22px 16px;
  gap: 5px;
}

.list-panel.is-empty :deep(.async-state-title),
.list-panel.is-empty :deep(.async-state h3),
.list-panel.is-empty :deep(.async-state strong) {
  font-size: 13.5px;
}

.knowledge-section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.knowledge-section-head h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
}

.knowledge-section-head p {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.knowledge-pending-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 6px;
}

.knowledge-pending-actions .el-button + .el-button {
  margin-left: 0;
}

/* 头部操作统一成 28px 胶囊，和「待处理」标签、输入框模式胶囊同一套视觉语言 */
.knowledge-pending-actions :deep(.el-button) {
  height: 28px;
  padding: 0 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.knowledge-pending-actions :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 0;
  white-space: nowrap;
}

.knowledge-pending-actions :deep(.el-button .el-icon) {
  font-size: 13px;
}

/* 主操作胶囊带一点柔和浮起，悬停更明显 */
.knowledge-pending-actions :deep(.el-button--primary:not(.is-disabled):hover) {
  box-shadow: 0 2px 8px color-mix(in srgb, var(--brand) 35%, transparent);
}

.knowledge-pending-tag {
  /* 固定占位宽度：覆盖「2 条待处理 / 12 条待处理 / 处理中 1/12」等文案，空态与有数据态按钮位置不变 */
  min-width: 104px;
  height: 28px;
  padding: 0 12px;
  justify-content: center;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

/* 无待审核条目时标签只占位不可见：避免 0 条 ↔ N 条 切换时左侧按钮水平跳动 */
.knowledge-pending-tag.is-placeholder {
  visibility: hidden;
}

/* 全选：胶囊化复选框 */
.knowledge-pending-actions .knowledge-batch-all {
  height: 28px;
  margin-right: 0;
  padding: 0 11px 0 9px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: transparent;
  font-variant-numeric: tabular-nums;
  transition: border-color 0.18s ease, background-color 0.18s ease;
}

.knowledge-pending-actions .knowledge-batch-all:hover:not(.is-disabled) {
  border-color: color-mix(in srgb, var(--brand) 45%, var(--border));
}

.knowledge-pending-actions .knowledge-batch-all.is-checked,
.knowledge-pending-actions .knowledge-batch-all.is-indeterminate {
  border-color: color-mix(in srgb, var(--brand) 45%, var(--border));
  background: var(--brand-soft);
}

.knowledge-pending-actions .knowledge-batch-all :deep(.el-checkbox__label) {
  padding-left: 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}

.knowledge-pending-actions .knowledge-batch-all.is-checked :deep(.el-checkbox__label),
.knowledge-pending-actions .knowledge-batch-all.is-indeterminate :deep(.el-checkbox__label) {
  color: var(--brand);
}

.knowledge-pending-actions .knowledge-batch-btn {
  min-width: 112px;
}

/* 按钮内的数量徽标：贴 right，随禁用态自动跟随 currentColor */
.knowledge-btn-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  margin-left: 6px;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, currentColor 16%, transparent);
  font-size: 11px;
  font-weight: 650;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

/* 取消：低权重文字按钮 */
.knowledge-pending-actions :deep(.el-button.knowledge-batch-cancel) {
  padding: 0 10px;
  color: var(--muted);
}

.knowledge-pending-actions :deep(.el-button.knowledge-batch-cancel:hover:not(.is-disabled)) {
  color: var(--text);
  background: var(--hover-bg);
}

.knowledge-row.is-batch {
  cursor: pointer;
}

.knowledge-row.is-selected,
.knowledge-row.is-selected:hover {
  background: color-mix(in srgb, var(--brand) 7%, transparent);
  box-shadow: inset 2px 0 0 var(--brand);
}

.knowledge-row-check {
  height: 18px;
  margin-right: 4px;
  vertical-align: middle;
}

.knowledge-row-check :deep(.el-checkbox__inner) {
  vertical-align: middle;
}

/* 已启用区块头部操作（AI 整合）：沿用待审核区 28px 胶囊按钮样式 */
.knowledge-consolidate-wrap {
  display: inline-flex;
}

.knowledge-web-learn-quota {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.knowledge-web-mode-wrap {
  display: inline-flex;
  align-items: center;
}

.knowledge-web-mode-wrap :deep(.el-switch__label) {
  color: var(--muted);
  font-size: 12px;
}

/* AI 整合预览弹窗 */
.consolidate-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.consolidate-summary {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: color-mix(in srgb, var(--brand) 6%, var(--panel));
}

.consolidate-summary-main {
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}

.consolidate-summary-desc {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.consolidate-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: min(50vh, 480px);
  overflow: auto;
  padding-right: 2px;
}

.consolidate-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
}

.consolidate-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}

.consolidate-card-title {
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
  line-height: 1.5;
}

.consolidate-card-from {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.consolidate-card-keywords {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.consolidate-card-body {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--hover-bg);
  color: var(--text);
  font-size: 12px;
  line-height: 1.75;
  white-space: pre-wrap;
}

.consolidate-kept {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
}

.consolidate-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.consolidate-footer .el-button + .el-button {
  margin-left: 0;
}

.consolidate-hint {
  margin-right: auto;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.knowledge-head,
.knowledge-row {
  grid-template-columns: minmax(260px, 1.7fr) minmax(220px, 1.3fr) 150px 190px;
}

.knowledge-summary {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-height: 18px;
}

.knowledge-keywords {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.knowledge-time,
.knowledge-static {
  color: var(--muted);
  font-size: 12px;
}

.knowledge-detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.knowledge-detail-meta,
.knowledge-detail-keywords {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 12px;
}

.knowledge-detail-body {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  color: var(--text);
  font-size: 13px;
  line-height: 1.8;
  white-space: pre-wrap;
}

.knowledge-sources h3 {
  margin: 0 0 6px;
  font-size: 13px;
}

.knowledge-sources p {
  margin: 4px 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.knowledge-detail-actions {
  display: flex;
  gap: 10px;
  padding-top: 4px;
}

@media (max-width: 768px) {
  .knowledge-head {
    display: none;
  }

  .knowledge-row {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
    min-width: 0;
    padding: 14px;
  }

  .knowledge-row .list-cell-strong {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px 6px;
    overflow: visible;
    line-height: 1.45;
    white-space: normal;
  }

  .knowledge-keywords {
    gap: 5px 6px;
  }

  .knowledge-time,
  .knowledge-type {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .knowledge-time::before,
  .knowledge-type::before {
    color: var(--muted);
    font-size: 11px;
    font-weight: 600;
    content: attr(data-label);
  }

  .knowledge-actions {
    margin-top: 2px;
    padding-top: 10px;
    border-top: 1px solid var(--border-muted);
    gap: 6px;
  }

  .knowledge-actions .row-action {
    min-height: 34px;
    padding: 6px 10px;
    font-size: 13px;
  }

  .knowledge-section {
    margin-top: 14px;
  }

  .knowledge-section-head {
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 10px;
  }

  .knowledge-section-head h2 {
    font-size: 15px;
  }

  .knowledge-pending-actions {
    flex-shrink: 1;
    flex-wrap: wrap;
    width: 100%;
    gap: 6px;
  }

  .knowledge-pending-actions .knowledge-batch-btn {
    min-width: 0;
    padding: 0 9px;
  }

  .knowledge-pending-actions .knowledge-batch-all {
    padding: 0 9px 0 7px;
  }

  .knowledge-row-check {
    height: 22px;
  }

  .knowledge-detail-body {
    padding: 12px;
  }

  .knowledge-detail-actions {
    flex-wrap: wrap;
  }

  .knowledge-active-actions {
    justify-content: flex-start;
  }

  .consolidate-footer {
    flex-wrap: wrap;
  }

  .consolidate-hint {
    width: 100%;
    margin-right: 0;
  }

  .consolidate-footer .el-button {
    flex: 1;
  }

  .consolidate-list {
    max-height: 46vh;
  }
}
</style>
