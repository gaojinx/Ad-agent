<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { ElMessage, ElMessageBox } from 'element-plus'
import {
  CircleCheck,
  CircleClose,
  Close,
  DataAnalysis,
  Delete,
  DocumentCopy,
  Download,
  MagicStick,
  Picture,
  Refresh,
  Search,
  UploadFilled,
  VideoCamera,
  VideoPlay,
  View,
  Warning,
} from '@element-plus/icons-vue'

import {
  aiFixMaterial,
  aiReviewMaterial,
  analyzeMaterial,
  bindMaterialCreative,
  deleteMaterial,
  fetchMaterialBlob,
  getMaterial,
  getAbVerdict,
  getLifecycleOverview,
  getMaterialPerformance,
  getPerformanceOverview,
  getWinningPatterns,
  replaceCreative,
  saveWinningPatternsKnowledge,
  type AbVerdict,
  type LifecycleOverview,
  listMaterials,
  renderMaterialStoryboard,
  runQualityReview,
  saveMaterialStoryboard,
  searchCreatives,
  uploadMaterial,
  type CreativeOption,
  type CreativePerformance,
  type MaterialDetailResult,
  type MaterialItem,
  type MaterialLimits,
  type MaterialRenderResult,
  type MaterialSummary,
  type MaterialUploadItem,
  type MaterialAIQuality,
  type PerformanceOverview,
  type WinningPatterns,
} from '@/api'
import AsyncState from '@/components/common/AsyncState.vue'
import EChart from '@/components/charts/EChart.vue'
import { useChatStore } from '@/stores/chat'
import { useIsMobile } from '@/composables/useIsMobile'

const router = useRouter()
const isMobile = useIsMobile()
const drawerSize = computed(() => (isMobile.value ? '100%' : '760px'))

const loading = ref(false)
const refreshing = ref(false)
const loaded = ref(false)
const loadError = ref('')
const uploading = ref(false)
const uploadingText = ref('')
const items = ref<MaterialItem[]>([])
const summary = ref<MaterialSummary>({
  total: 0,
  render: 0,
  upload: 0,
  video: 0,
  image: 0,
  analyzed: 0,
  avg_score: null,
})
const limits = ref<MaterialLimits>({
  max_video_bytes: 200 * 1024 * 1024,
  max_image_bytes: 20 * 1024 * 1024,
  max_video_duration_sec: 180,
  video_extensions: ['.mp4', '.mov', '.webm', '.mkv', '.m4v'],
  image_extensions: ['.png', '.jpg', '.jpeg', '.webp', '.bmp'],
})
const keyword = ref('')
const sourceFilter = ref<'all' | 'render' | 'upload'>('all')
const kindFilter = ref<'all' | 'video' | 'image'>('all')
const fileInput = ref<HTMLInputElement | null>(null)

const drawerVisible = ref(false)
const detailLoading = ref(false)
const detailError = ref('')
const detail = ref<MaterialDetailResult | null>(null)
const activeId = ref('')
const analyzing = ref(false)
const analyzingId = ref('')
const pendingAnalyzeId = ref('')
const batchAnalyzing = ref(false)
const batchProgress = ref('')
const draftText = ref('')
const saving = ref(false)
const rendering = ref(false)
const renderResult = ref<MaterialRenderResult | null>(null)
const renderError = ref('')
const savedStoryboardName = ref('')

const selectedPlatform = ref('douyin')
const aiReviewing = ref(false)
const aiFixing = ref(false)
const fixingKey = ref('')
const aiFixSummary = ref('')
const aiFixChanges = ref<string[]>([])
const aiFixNotes = ref<string[]>([])
const aiFixError = ref('')

/** 鉴权媒体（缩略图/关键帧/原视频/成片）统一走 axios blob + object URL 缓存 */
const mediaUrls = reactive<Record<string, string>>({})
const mediaPending = new Map<string, Promise<string>>()

/* ---------------- 效果总览（分析主功能） ---------------- */
const chatStore = useChatStore()
const activeTab = ref<'overview' | 'library'>('overview')
const overviewDays = ref<7 | 30>(7)
const overview = ref<PerformanceOverview | null>(null)
const overviewLoading = ref(false)
const overviewError = ref('')
const patterns = ref<WinningPatterns | null>(null)
const lifecycle = ref<LifecycleOverview | null>(null)

const STAGE_TONE: Record<string, string> = {
  new: 'info',
  stable: 'good',
  declining: 'warn',
  exhausted: 'bad',
}

/** 衰退换新：带起量期特征跳工坊 AI 一键成片 */
function generateRefresh(brief?: string): void {
  if (!brief) return
  void router.push({ path: '/video-studio', query: { aiBrief: brief.slice(0, 400) } })
}

/** 登记换新替换关系：新创意投放满 7 个投放日后自动回访对比新旧并写通知 */
async function markReplaced(entry: { creative_id: number; title: string; creative_title: string }): Promise<void> {
  const label = entry.creative_title || entry.title || `创意 ${entry.creative_id}`
  try {
    const { value } = await ElMessageBox.prompt(
      `输入接替「${label}」的新创意 ID（新素材绑定投放后的 creative_id）：`,
      '登记换新替换',
      {
        confirmButtonText: '登记',
        cancelButtonText: '取消',
        inputPattern: /^\d+$/,
        inputErrorMessage: '创意 ID 需为数字',
      },
    )
    const newId = Number(value)
    if (!newId) return
    await replaceCreative(entry.creative_id, newId)
    ElMessage.success('已登记换新替换：新创意投满 7 个投放日后自动对比新旧并写通知')
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error instanceof Error ? error.message : '登记失败')
  }
}

/** 样本充足度角标：优先用后端 ab_stats 口径（sample_note），旧数据回退本地估算 */
function sampleHint(item: { cost?: number | null; conversion?: number; leads?: number; sample_note?: string }): string {
  if (item.sample_note) return item.sample_note
  const cost = Number(item.cost ?? 0)
  if (cost < 300) return `样本不足（¥${Math.round(cost)}）`
  if ((item.conversion ?? 0) < 10 && (item.leads ?? 0) < 10) return '样本不足（转化偏少）'
  return ''
}

/* 对比弹窗的 A/B 显著性判定（恰好 2 条且都关联创意时可用） */
const abResult = ref<AbVerdict | null>(null)
const abLoading = ref(false)

const abPair = computed(() => {
  const linked = compareItems.value.filter((item) => item.creative_id)
  return linked.length === 2 ? linked : null
})

async function runAbVerdict(): Promise<void> {
  const pair = abPair.value
  if (!pair || abLoading.value) return
  abLoading.value = true
  abResult.value = null
  try {
    abResult.value = await getAbVerdict(
      pair[0].creative_id as number,
      pair[1].creative_id as number,
    )
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'A/B 判定失败')
  } finally {
    abLoading.value = false
  }
}

/** 待处理：未分析 / 评级弱 / 上传被阻断的素材，总览页直接给行动入口 */
const pendingItems = computed(() =>
  items.value.filter(
    (item) =>
      !item.analyzed ||
      (item.grade && item.grade !== '优秀' && item.grade !== '良好') ||
      item.upload_status === 'blocked',
  ),
)

const QUADRANT_META: Record<string, { label: string; tone: string; action: string }> = {
  high_quality_high_roi: { label: '高质高效', tone: 'good', action: '可放量：复制同款结构追加预算' },
  high_quality_low_roi: { label: '高质低效', tone: 'warn', action: '优化定向或文案：画质没问题，别急着重做' },
  low_quality_high_roi: { label: '低质高效', tone: 'warn', action: '翻新画质再放量：内容能跑，制作拖后腿' },
  low_quality_low_roi: { label: '低质低效', tone: 'bad', action: '建议淘汰：停投止损，腾出预算' },
}

/** 四象限散点图：X 体检分 · Y ROI，中线为及格线 */
const quadrantOption = computed(() => {
  const data = overview.value?.items
    .filter(
      (item) => item.linked && (item.quality_score ?? item.score) !== null && item.roi !== null,
    )
    .map((item) => ({
      value: [Number(item.quality_score ?? item.score), Number(item.roi), item.cost, item.cpl ?? 0],
      name: item.creative_title || item.title,
      materialId: item.material_id,
    })) || []
  const roiFloor = overview.value?.roi_floor ?? 1.2
  return {
    grid: { left: 48, right: 24, top: 32, bottom: 40 },
    tooltip: {
      trigger: 'item' as const,
      formatter: (params: { data: { name: string; value: number[] } }) => {
        const [score, roi, cost, cpl] = params.data.value
        return `<b>${params.data.name}</b><br/>体检 ${score} 分 · ROI ${roi}<br/>消耗 ¥${cost} · CPL ¥${cpl}`
      },
    },
    xAxis: {
      type: 'value' as const,
      name: '内容分*',
      min: 0,
      max: 100,
      splitLine: { show: false },
      axisLine: { lineStyle: { color: '#8b949e' } },
    },
    yAxis: {
      type: 'value' as const,
      name: 'ROI',
      splitLine: { show: false },
      axisLine: { lineStyle: { color: '#8b949e' } },
    },
    series: [
      {
        type: 'scatter' as const,
        symbolSize: (value: number[]) => Math.max(10, Math.min(34, Math.sqrt(value[2] || 1) / 2)),
        itemStyle: { opacity: 0.85 },
        data,
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { color: '#8b949e', type: 'dashed' as const, opacity: 0.5 },
          label: { show: false },
          data: [{ xAxis: overview.value?.score_floor ?? 60 }, { yAxis: roiFloor }],
        },
      },
    ],
  }
})

async function loadOverview(): Promise<void> {
  overviewLoading.value = true
  overviewError.value = ''
  try {
    const [overviewRes, patternsRes, lifecycleRes] = await Promise.all([
      getPerformanceOverview(overviewDays.value),
      getWinningPatterns(overviewDays.value).catch(() => null),
      getLifecycleOverview(overviewDays.value).catch(() => null),
    ])
    overview.value = overviewRes
    patterns.value = patternsRes
    lifecycle.value = lifecycleRes
  } catch (error) {
    overviewError.value = error instanceof Error ? error.message : '效果总览加载失败'
  } finally {
    overviewLoading.value = false
  }
}

function openOverviewMaterial(materialId: string): void {
  const target = items.value.find((item) => item.id === materialId)
  if (target) void openDetail(target)
  else ElMessage.info('该素材不在当前列表，请回到素材库查看')
}

/** 把分析结论变成创作约束：TOP 共性注入工坊 AI 生成分镜 */
function generateFromPatterns(): void {
  const brief = patterns.value?.brief
  if (!brief) return
  void router.push({ path: '/video-studio', query: { aiBrief: brief.slice(0, 400) } })
}

/** 把高效素材共性沉淀为知识：对话里问「高效素材共性 / 按什么特征生成」直接引用这份结论 */
const patternsSaving = ref(false)
async function savePatternsAsKnowledge(): Promise<void> {
  if (patternsSaving.value || !patterns.value?.ok) return
  patternsSaving.value = true
  try {
    const result = await saveWinningPatternsKnowledge(overviewDays.value, 8)
    if (result.ok) {
      ElMessage.success('已沉淀为知识：对话里问「高效素材有什么共性 / 按什么特征生成」会直接引用这份结论')
    } else {
      ElMessage.warning(result.reason || '共性沉淀失败：窗口内暂无满足消耗门槛的创意')
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '共性沉淀失败')
  } finally {
    patternsSaving.value = false
  }
}

/** 从效果区块带上下文去问数（NL2SQL） */
function askAboutCreative(title: string): void {
  void chatStore.navigateAsk(`最近7天创意「${title}」的消耗、线索成本和ROI`)
}

/* ---------------- 素材 ↔ 创意绑定与单素材效果 ---------------- */
const performance = ref<CreativePerformance | null>(null)
const perfLoading = ref(false)
const perfError = ref('')
const creativeKeyword = ref('')
const creativeCandidates = ref<CreativeOption[]>([])
const creativeSearching = ref(false)
const binding = ref(false)

async function loadPerformance(materialId: string, creativeId: number | null): Promise<void> {
  performance.value = null
  perfError.value = ''
  if (!creativeId) return
  perfLoading.value = true
  try {
    performance.value = await getMaterialPerformance(materialId, overviewDays.value)
  } catch (error) {
    perfError.value = error instanceof Error ? error.message : '投放效果加载失败'
  } finally {
    perfLoading.value = false
  }
}

async function searchCreativeOptions(query: string): Promise<void> {
  creativeSearching.value = true
  try {
    creativeCandidates.value = await searchCreatives(query.trim(), 20)
  } catch {
    creativeCandidates.value = []
  } finally {
    creativeSearching.value = false
  }
}

let creativeSearchTimer: number | undefined
function onCreativeKeywordInput(): void {
  window.clearTimeout(creativeSearchTimer)
  creativeSearchTimer = window.setTimeout(() => {
    void searchCreativeOptions(creativeKeyword.value)
  }, 300)
}

async function bindCreative(creativeId: number | null): Promise<void> {
  const id = activeId.value
  if (!id || binding.value) return
  binding.value = true
  try {
    await bindMaterialCreative(id, creativeId)
    ElMessage.success(creativeId ? '已关联投放创意' : '已解除关联')
    creativeKeyword.value = ''
    creativeCandidates.value = []
    await loadList(true)
    const fresh = items.value.find((item) => item.id === id)
    if (fresh && detail.value) detail.value.material = { ...detail.value.material, ...fresh }
    await loadPerformance(id, creativeId)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '关联失败')
  } finally {
    binding.value = false
  }
}

const perfTrendOption = computed(() => {
  const trend = performance.value?.trend || []
  if (!trend.length) return null
  const days = trend.map((point) => point.date.slice(5))
  return {
    grid: { left: 44, right: 16, top: 24, bottom: 24 },
    tooltip: { trigger: 'axis' as const },
    xAxis: { type: 'category' as const, data: days },
    yAxis: { type: 'value' as const, scale: true },
    series: [
      {
        type: 'line' as const,
        name: '消耗',
        data: trend.map((point) => point.cost),
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 2 },
      },
      {
        type: 'line' as const,
        name: '线索',
        data: trend.map((point) => point.leads),
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 2 },
      },
    ],
  }
})

function perfDelta(key: string): string {
  const value = performance.value?.deltas?.[key]
  if (value === null || value === undefined) return ''
  return `${value >= 0 ? '+' : ''}${value.toFixed(1)}%`
}

/* ---------------- 筛选 / 排序 / 对比 / 评分口径 ---------------- */
const gradeFilter = ref<'all' | 'good' | 'fair' | 'weak' | 'unanalyzed'>('all')
const linkedFilter = ref<'all' | 'linked' | 'unlinked'>('all')
const sortBy = ref<'time' | 'score' | 'cost' | 'roi'>('time')

const filteredItems = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return items.value.filter((item) => {
    if (sourceFilter.value !== 'all' && item.source !== sourceFilter.value) return false
    if (kindFilter.value !== 'all' && item.kind !== kindFilter.value) return false
    if (linkedFilter.value === 'linked' && !item.creative_id) return false
    if (linkedFilter.value === 'unlinked' && item.creative_id) return false
    if (gradeFilter.value !== 'all') {
      if (gradeFilter.value === 'unanalyzed') {
        if (item.analyzed) return false
      } else if (gradeFilter.value === 'good') {
        if (!item.analyzed || (item.grade !== '优秀' && item.grade !== '良好')) return false
      } else if (gradeFilter.value === 'fair') {
        if (item.grade !== '一般') return false
      } else if (item.grade === '优秀' || item.grade === '良好' || !item.analyzed) {
        return false
      }
    }
    if (kw && !item.name.toLowerCase().includes(kw)) return false
    return true
  })
})

/** 效果分映射表：material_id → 创意效果（用于列表按 ROI 排序与卡片展示） */
const perfByMaterial = computed(() => {
  const map = new Map<string, { roi: number | null; cost: number }>()
  for (const item of overview.value?.items || []) {
    if (item.material_id) map.set(item.material_id, { roi: item.roi, cost: item.cost })
  }
  return map
})

const sortedItems = computed(() => {
  const list = [...filteredItems.value]
  if (sortBy.value === 'score') {
    list.sort((a, b) => (b.score ?? -1) - (a.score ?? -1))
  } else if (sortBy.value === 'roi') {
    list.sort(
      (a, b) =>
        (perfByMaterial.value.get(b.id)?.roi ?? -Infinity) -
        (perfByMaterial.value.get(a.id)?.roi ?? -Infinity),
    )
  } else if (sortBy.value === 'cost') {
    list.sort(
      (a, b) =>
        (perfByMaterial.value.get(b.id)?.cost ?? 0) - (perfByMaterial.value.get(a.id)?.cost ?? 0),
    )
  }
  return list
})

/* 素材对比：勾选最多 3 条横向对比体检维度 */
const compareIds = ref<string[]>([])
const compareVisible = ref(false)

watch(compareVisible, (visible) => {
  if (!visible) abResult.value = null
})

function toggleCompare(id: string): void {
  if (compareIds.value.includes(id)) {
    compareIds.value = compareIds.value.filter((entry) => entry !== id)
    return
  }
  if (compareIds.value.length >= 3) {
    ElMessage.info('最多同时对比 3 条素材')
    return
  }
  compareIds.value = [...compareIds.value, id]
}

const compareItems = computed(() =>
  compareIds.value
    .map((id) => items.value.find((item) => item.id === id))
    .filter((item): item is MaterialItem => !!item),
)

/* ---------------- 批量管理 ---------------- */
const batchMode = ref(false)
const batchSelectedIds = ref<string[]>([])
const batchRunning = ref(false)
const batchActionText = ref('')

const batchSelectedMaterials = computed(() =>
  sortedItems.value.filter((item) => batchSelectedIds.value.includes(item.id)),
)
const batchSelectedUnanalyzed = computed(() =>
  batchSelectedMaterials.value.filter((item) => !item.analyzed),
)
const batchSelectedVideos = computed(() =>
  batchSelectedMaterials.value.filter((item) => item.kind === 'video'),
)
const batchSelectedDeletable = computed(() =>
  batchSelectedMaterials.value.filter((item) => !item.readonly),
)
const batchSelectedReadonlyCount = computed(
  () => batchSelectedMaterials.value.length - batchSelectedDeletable.value.length,
)
const batchAllSelected = computed(
  () =>
    sortedItems.value.length > 0 &&
    sortedItems.value.every((item) => batchSelectedIds.value.includes(item.id)),
)
const batchSomeSelected = computed(
  () => batchSelectedMaterials.value.length > 0 && !batchAllSelected.value,
)
const batchBusy = computed(
  () => batchRunning.value || batchAnalyzing.value || analyzing.value || uploading.value,
)

watch([keyword, sourceFilter, kindFilter, gradeFilter, linkedFilter], () => {
  if (batchMode.value) batchSelectedIds.value = []
})

function isBatchSelected(id: string): boolean {
  return batchSelectedIds.value.includes(id)
}

function toggleBatchSelect(id: string): void {
  if (batchSelectedIds.value.includes(id)) {
    batchSelectedIds.value = batchSelectedIds.value.filter((entry) => entry !== id)
  } else {
    batchSelectedIds.value = [...batchSelectedIds.value, id]
  }
}

function toggleBatchSelectAll(checked: string | number | boolean): void {
  batchSelectedIds.value = checked ? sortedItems.value.map((item) => item.id) : []
}

function clearBatchSelection(): void {
  batchSelectedIds.value = []
}

function toggleBatchMode(): void {
  batchMode.value = !batchMode.value
  batchSelectedIds.value = []
  batchActionText.value = ''
}

function onMaterialCardClick(item: MaterialItem): void {
  if (batchMode.value) {
    toggleBatchSelect(item.id)
    return
  }
  void openDetail(item)
}

const unanalyzedCount = computed(() => items.value.filter((item) => !item.analyzed).length)

const uploadCheck = computed(() => detail.value?.analysis?.upload_check || null)
const platformChecks = computed(() => uploadCheck.value?.platforms || [])
const currentPlatformCheck = computed(() => {
  const list = platformChecks.value
  return list.find((entry) => entry.id === selectedPlatform.value) || list[0] || null
})
const aiCompliance = computed(() => detail.value?.analysis?.ai_compliance || null)
const aiQuality = computed<MaterialAIQuality | null>(
  () => detail.value?.analysis?.ai_quality || null,
)
const qualityReviewing = ref(false)

async function runQualityReviewAction(): Promise<void> {
  const id = activeId.value
  if (!id || qualityReviewing.value) return
  if (detail.value?.material.kind !== 'video') {
    ElMessage.info('内容质量评估目前仅支持视频素材')
    return
  }
  qualityReviewing.value = true
  try {
    const res = await runQualityReview(id)
    if (activeId.value !== id) return
    const preservedDraft = draftText.value
    detail.value = res.detail
    draftText.value = preservedDraft
    syncDraftScenes()
    prefetchDetailMedia(res.detail)
    ElMessage.success(
      `内容质量评估完成：${res.ai_quality.content_score} 分（${res.ai_quality.grade_label}）`,
    )
    await loadList(true)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'AI 内容质量评估失败')
  } finally {
    qualityReviewing.value = false
  }
}
const fixableCount = computed(() => {
  const check = currentPlatformCheck.value
  if (!check) return 0
  return [...(check.blockers || []), ...(check.warnings || [])].filter(
    (item) =>
      !item.fixed_in_draft && (item.fix_type === 'ai_fix' || item.fix_type === 'ai_fix_rerender'),
  ).length
})
const canAiFix = computed(
  () =>
    !!detail.value?.analysis?.storyboard_renderable &&
    !aiFixing.value &&
    !aiReviewing.value &&
    !rendering.value &&
    !analyzing.value,
)
const canAiReview = computed(
  () =>
    detail.value?.material.kind === 'video' &&
    !aiReviewing.value &&
    !aiFixing.value &&
    !analyzing.value,
)

/** 渲染完成后从素材库反查新成片，便于一键跳转查看 */
const renderedMaterial = computed<MaterialItem | null>(() => {
  const jobId = renderResult.value?.job_id
  if (!jobId) return null
  return items.value.find((item) => item.source === 'render' && item.job_id === jobId) || null
})

const statCards = computed(() => [
  {
    label: '素材总数',
    value: String(summary.value.total),
    sub: `视频 ${summary.value.video} · 图片 ${summary.value.image}`,
  },
  {
    label: '渲染成片',
    value: String(summary.value.render),
    sub: '由「视频渲染」自动入库',
  },
  {
    label: '上传素材',
    value: String(summary.value.upload),
    sub: `上限 视频 ${Math.round(limits.value.max_video_bytes / 1024 / 1024)}MB · 图片 ${Math.round(limits.value.max_image_bytes / 1024 / 1024)}MB`,
  },
  {
    label: '平均评分',
    value: summary.value.avg_score === null ? '—' : String(summary.value.avg_score),
    sub: `已分析 ${summary.value.analyzed} / ${summary.value.total} 个`,
  },
])

const ringStyle = computed<Record<string, string>>(() => {
  const score = detail.value?.analysis?.score ?? 0
  const clamped = Math.max(0, Math.min(100, score))
  const color =
    score >= 90
      ? 'var(--success)'
      : score >= 75
        ? 'var(--brand)'
        : score >= 60
          ? 'var(--warning)'
          : 'var(--danger)'
  return { '--ring-pct': `${clamped}%`, '--ring-color': color }
})

const scoreHeadline = computed(() => {
  const analysis = detail.value?.analysis
  if (!analysis) return ''
  if (!analysis.issues.length) {
    return analysis.score >= 90 ? '表现优秀，可直接进入投放测试' : '未发现明显问题，可结合投放数据继续观察'
  }
  return `发现 ${analysis.issues.length} 条体检提示，建议先处理再投放`
})

const metrics = computed<Array<{ label: string; value: string }>>(() => {
  const current = detail.value
  const analysis = current?.analysis
  if (!current || !analysis) return []
  const probe = analysis.probe
  const rows: Array<{ label: string; value: string }> = [
    { label: '分辨率', value: probe.width && probe.height ? `${probe.width}×${probe.height}` : '—' },
  ]
  if (analysis.kind === 'video') {
    rows.push({ label: '时长', value: formatDuration(probe.duration) })
    rows.push({ label: '帧率', value: `${probe.fps || '—'}fps` })
    rows.push({
      label: '视频编码',
      value: `${probe.video_codec || '—'} / ${probe.pix_fmt || '—'}`,
    })
    rows.push({ label: '音频编码', value: probe.audio_codec || '无音轨' })
    if (analysis.audio.has_audio) {
      rows.push({
        label: '音量',
        value: analysis.audio.silent
          ? '检测到静音'
          : `平均 ${analysis.audio.mean_db ?? '—'} dB · 峰值 ${analysis.audio.peak_db ?? '—'} dB`,
      })
    }
    rows.push({
      label: '镜头节奏',
      value: `${analysis.shots.count} 个镜头 · 平均 ${analysis.shots.avg_duration.toFixed(2)}s`,
    })
  } else {
    rows.push({ label: '图片格式', value: `${probe.format || '—'} · ${probe.mode || '—'}` })
  }
  rows.push({ label: '文件大小', value: formatSize(current.material.size_bytes) })
  if (analysis.render?.job_id) {
    rows.push({
      label: '渲染任务',
      value: `${analysis.render.job_id}${analysis.render.storyboard_name ? ` · ${analysis.render.storyboard_name}` : ''}`,
    })
  }
  rows.push({ label: '分析耗时', value: `${analysis.elapsed_sec.toFixed(1)}s` })
  return rows
})

function formatDuration(seconds: number): string {
  const value = Number(seconds) || 0
  if (value >= 60) {
    const minutes = Math.floor(value / 60)
    const rest = Math.round(value % 60)
    return `${minutes}分${String(rest).padStart(2, '0')}秒`
  }
  return `${value.toFixed(1)}s`
}

function formatSize(bytes: number): string {
  const value = Number(bytes) || 0
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)}MB`
  if (value >= 1024) return `${(value / 1024).toFixed(1)}KB`
  return `${value}B`
}

function formatTime(iso: string): string {
  if (!iso) return '—'
  return iso.replace('T', ' ').slice(0, 16)
}

function gradeClass(grade: string): string {
  if (grade === '优秀') return 'excellent'
  if (grade === '良好') return 'good'
  if (grade === '一般') return 'fair'
  return 'weak'
}

function scoreLevel(score: number): string {
  if (score >= 90) return 'excellent'
  if (score >= 75) return 'good'
  if (score >= 60) return 'fair'
  return 'weak'
}

function frameUrl(path: string): string {
  return path ? mediaUrls[path] || '' : ''
}

async function ensureMedia(path: string): Promise<string> {
  if (!path) return ''
  const existing = mediaUrls[path]
  if (existing) return existing
  const pending = mediaPending.get(path)
  if (pending) return pending
  const task = fetchMaterialBlob(path)
    .then((blob) => {
      const url = URL.createObjectURL(blob)
      mediaUrls[path] = url
      return url
    })
    .catch(() => '')
    .finally(() => mediaPending.delete(path))
  mediaPending.set(path, task)
  return task
}

function disposeMedia(): void {
  for (const url of Object.values(mediaUrls)) {
    try {
      URL.revokeObjectURL(url)
    } catch {
      /* ignore */
    }
  }
  for (const key of Object.keys(mediaUrls)) delete mediaUrls[key]
  mediaPending.clear()
}

function prefetchDetailMedia(res: MaterialDetailResult | null): void {
  if (!res) return
  if (res.material.download_url) void ensureMedia(res.material.download_url)
  const analysis = res.analysis
  if (!analysis) return
  for (const frame of analysis.visual?.keyframes || []) {
    if (frame.url) void ensureMedia(frame.url)
  }
  for (const scene of analysis.shots?.scenes || []) {
    if (scene.frame_url) void ensureMedia(scene.frame_url)
  }
}

async function loadList(silent = false): Promise<void> {
  if (!silent) {
    if (!loaded.value) loading.value = true
    else refreshing.value = true
    loadError.value = ''
  }
  try {
    const res = await listMaterials({ limit: 300 })
    items.value = res.items
    summary.value = res.summary
    limits.value = res.limits
    loaded.value = true
    loadError.value = ''
    for (const item of res.items) {
      if (item.thumbnail_url) void ensureMedia(item.thumbnail_url)
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : '素材列表加载失败'
    if (!loaded.value) loadError.value = message
    else if (!silent) ElMessage.error(message)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

function reloadList(): void {
  void loadList(true)
}

function resetAiFixState(): void {
  aiFixSummary.value = ''
  aiFixChanges.value = []
  aiFixNotes.value = []
  aiFixError.value = ''
  fixingKey.value = ''
}

function resetDetailState(): void {
  detail.value = null
  detailError.value = ''
  draftText.value = ''
  renderResult.value = null
  renderError.value = ''
  savedStoryboardName.value = ''
  pendingAnalyzeId.value = ''
  selectedPlatform.value = 'douyin'
  resetAiFixState()
}

function applyDetail(res: MaterialDetailResult): void {
  detail.value = res
  draftText.value = res.analysis?.storyboard_draft
    ? JSON.stringify(res.analysis.storyboard_draft, null, 2)
    : ''
  syncDraftScenes()
  savedStoryboardName.value = ''
  const platforms = res.analysis?.upload_check?.platforms || []
  if (!platforms.some((entry) => entry.id === selectedPlatform.value)) {
    selectedPlatform.value = platforms[0]?.id || 'douyin'
  }
  prefetchDetailMedia(res)
  void loadPerformance(res.material.id, res.material.creative_id ?? null)
  for (const scene of res.analysis?.shots?.scenes || []) {
    if (scene.frame_url) void ensureMedia(scene.frame_url)
  }
}

/** 问题按可操作性分组：必改（error，阻断投放）/ 建议（warn）/ 可选（info） */
const issueGroups = computed(() => {
  const issues = detail.value?.analysis?.issues || []
  return [
    { key: 'error', label: '必改 · 阻断投放', list: issues.filter((item) => item.level === 'error') },
    { key: 'warn', label: '建议 · 影响效果', list: issues.filter((item) => item.level === 'warn') },
    { key: 'info', label: '可选 · 了解即可', list: issues.filter((item) => item.level === 'info') },
  ].filter((group) => group.list.length)
})

/* ---------------- 分镜表单编辑（JSON 降级为高级视图） ---------------- */
interface DraftSceneRow {
  id: string
  duration: number
  title: string
  subtitle: string
  image: string
  color: string
  video: string
  frameUrl: string
}
const draftScenes = ref<DraftSceneRow[]>([])
const draftMeta = ref<Record<string, unknown>>({})
const showDraftJson = ref(false)

/** 从 draftText 解析出表单行；镜头画面预览复用抽帧结果 */
function syncDraftScenes(): void {
  draftScenes.value = []
  try {
    const parsed = JSON.parse(draftText.value || '{}') as Record<string, unknown>
    const scenes = Array.isArray(parsed.scenes) ? parsed.scenes : []
    const shotFrames =
      detail.value?.analysis?.shots?.scenes?.map((scene) => scene.frame_url || '') || []
    draftMeta.value = parsed
    draftScenes.value = scenes.map((scene, index) => {
      const row = (scene || {}) as Record<string, unknown>
      const image = typeof row.image === 'string' ? row.image : ''
      return {
        id: `${index}-${typeof row.id === 'string' ? row.id : index + 1}`,
        duration: Number(row.duration) || 0,
        title: typeof row.title === 'string' ? row.title : '',
        subtitle: typeof row.subtitle === 'string' ? row.subtitle : '',
        image,
        color: typeof row.color === 'string' ? row.color : '',
        video: typeof row.video === 'string' ? row.video : '',
        frameUrl: shotFrames[index] || '',
      }
    })
  } catch {
    /* JSON 非法时保留原文本，表单区显示提示 */
  }
}

/** 表单改动写回 draftText（draftText 仍是保存/渲染的唯一数据源） */
function updateDraftFromScenes(): void {
  const meta = { ...draftMeta.value } as Record<string, unknown>
  meta.scenes = draftScenes.value.map((row) => {
    const scene: Record<string, unknown> = {}
    if (row.title) scene.title = row.title
    if (row.subtitle) scene.subtitle = row.subtitle
    scene.duration = row.duration
    if (row.image) scene.image = row.image
    else if (row.video) scene.video = row.video
    else scene.color = row.color || '#101828'
    return scene
  })
  draftText.value = JSON.stringify(meta, null, 2)
}

function patchScene(index: number, patch: Partial<DraftSceneRow>): void {
  const next = draftScenes.value.map((row, i) => (i === index ? { ...row, ...patch } : row))
  draftScenes.value = next
  updateDraftFromScenes()
}

function removeScene(index: number): void {
  draftScenes.value = draftScenes.value.filter((_row, i) => i !== index)
  updateDraftFromScenes()
}

function moveScene(index: number, direction: -1 | 1): void {
  const target = index + direction
  if (target < 0 || target >= draftScenes.value.length) return
  const next = [...draftScenes.value]
  ;[next[index], next[target]] = [next[target], next[index]]
  draftScenes.value = next
  updateDraftFromScenes()
}

function uploadStatusClass(status?: string): string {
  if (status === 'pass') return 'pass'
  if (status === 'blocked') return 'blocked'
  return 'warn'
}

function uploadItemKey(scope: string, index: number, item: MaterialUploadItem): string {
  return `${currentPlatformCheck.value?.id || selectedPlatform.value}:${scope}:${index}:${item.code}`
}

function fmtNum(value: number): string {
  const n = Number(value) || 0
  return Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10)
}

function platformRequirement(check: {
  aspect: string
  width: number
  height: number
  min_duration: number
  max_duration: number
  max_size_mb: number
  fps_min: number
}): string {
  return `${check.aspect} · ${check.width}×${check.height} · ${fmtNum(check.min_duration)}~${fmtNum(check.max_duration)}s · ≤${fmtNum(check.max_size_mb)}MB · ≥${check.fps_min}fps`
}

function fixActionLabel(item: MaterialUploadItem, key: string): string {
  if (fixingKey.value === key) return '修复中…'
  if (item.fix_type === 'ai_review') return 'AI 视觉检测'
  return 'AI 修改'
}

function triggerItemAction(item: MaterialUploadItem, scope: string, index: number): void {
  if (item.fix_type === 'ai_review') {
    void runAiReview()
    return
  }
  if (item.fix_type !== 'ai_fix' && item.fix_type !== 'ai_fix_rerender') return
  const key = uploadItemKey(scope, index, item)
  if (item.fix_type === 'ai_fix_rerender') {
    void runAiFix({ key })
    return
  }
  const instruction = [item.title, item.detail, item.advice].filter(Boolean).join('；').slice(0, 280)
  void runAiFix({
    key,
    instruction,
    issueIds: item.ai_issue_id ? [item.ai_issue_id] : [],
  })
}

function scrollToDraft(): void {
  const target = document.getElementById('md-draft-section')
  target?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function openDetail(item: MaterialItem): Promise<void> {
  drawerVisible.value = true
  activeId.value = item.id
  resetDetailState()
  detailLoading.value = true
  try {
    const res = await getMaterial(item.id)
    if (activeId.value !== item.id) return
    applyDetail(res)
  } catch (error) {
    if (activeId.value === item.id) {
      detailError.value = error instanceof Error ? error.message : '素材详情加载失败'
    }
    return
  } finally {
    if (activeId.value === item.id) detailLoading.value = false
  }
  if (detail.value && !detail.value.analysis && activeId.value === item.id) {
    await runAnalyze(item.id, false)
  }
}

async function runAnalyze(id: string, force: boolean): Promise<void> {
  if (analyzing.value) {
    if (analyzingId.value !== id) {
      pendingAnalyzeId.value = id
      ElMessage.info('正在分析其他素材，完成后会自动继续当前素材')
    }
    return
  }
  analyzingId.value = id
  analyzing.value = true
  detailError.value = ''
  renderResult.value = null
  renderError.value = ''
  savedStoryboardName.value = ''
  resetAiFixState()
  try {
    const res = await analyzeMaterial(id, force)
    if (activeId.value === id && drawerVisible.value && detail.value?.material.id === id) {
      applyDetail(res)
    }
    if (res.warning) ElMessage.warning(res.warning)
    await loadList(true)
  } catch (error) {
    const message = error instanceof Error ? error.message : '素材分析失败'
    if (activeId.value === id && drawerVisible.value) {
      detailError.value = message
    } else {
      ElMessage.error(message)
    }
  } finally {
    analyzing.value = false
    analyzingId.value = ''
    const nextId = pendingAnalyzeId.value
    pendingAnalyzeId.value = ''
    // 排队中的素材：抽屉正停留在它、或抽屉已关闭（卡片分析）时继续；抽屉已切走则放弃
    if (nextId && (!drawerVisible.value || activeId.value === nextId)) {
      void runAnalyze(nextId, false)
    }
  }
}

function analyzeAllPending(): void {
  if (batchAnalyzing.value || analyzing.value || uploading.value) return
  const pending = items.value.filter((item) => !item.analyzed)
  if (!pending.length) {
    ElMessage.info('所有素材都已分析')
    return
  }
  batchAnalyzing.value = true
  void (async () => {
    let done = 0
    try {
      for (let index = 0; index < pending.length; index += 1) {
        const item = pending[index]
        batchProgress.value = `正在分析未分析素材 ${index + 1}/${pending.length}：${item.name}`
        try {
          await analyzeMaterial(item.id, false)
          done += 1
        } catch (error) {
          ElMessage.error(
            `「${item.name}」分析失败：${error instanceof Error ? error.message : '未知错误'}`,
          )
        }
      }
      if (done) ElMessage.success(`已完成 ${done} 个素材分析`)
      await loadList(true)
    } finally {
      batchAnalyzing.value = false
      batchProgress.value = ''
    }
  })()
}

function retryAnalyze(force = true): void {
  if (!activeId.value) return
  if (!detail.value) {
    const item = items.value.find((entry) => entry.id === activeId.value)
    if (item) void openDetail(item)
    return
  }
  void runAnalyze(activeId.value, force)
}

function analyzeFromCard(item: MaterialItem): void {
  void runAnalyze(item.id, false)
}

function pickFiles(): void {
  if (uploading.value) return
  fileInput.value?.click()
}

async function onFilesPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  uploading.value = true
  let lastId = ''
  try {
    for (let index = 0; index < files.length; index += 1) {
      const file = files[index]
      const ext = `.${(file.name.split('.').pop() || '').toLowerCase()}`
      const isVideo = limits.value.video_extensions.includes(ext)
      const isImage = limits.value.image_extensions.includes(ext)
      if (!isVideo && !isImage) {
        ElMessage.warning(`「${file.name}」格式不支持，已跳过`)
        continue
      }
      const cap = isVideo ? limits.value.max_video_bytes : limits.value.max_image_bytes
      if (file.size > cap) {
        ElMessage.warning(`「${file.name}」超过 ${Math.round(cap / 1024 / 1024)}MB 限制，已跳过`)
        continue
      }
      uploadingText.value = `正在上传并分析 ${index + 1}/${files.length}：${file.name}`
      try {
        const res = await uploadMaterial(file)
        lastId = res.material.id
        if (res.warning) ElMessage.warning(res.warning)
        else ElMessage.success(`「${file.name}」已入库并完成分析`)
      } catch (error) {
        ElMessage.error(
          `「${file.name}」上传失败：${error instanceof Error ? error.message : '未知错误'}`,
        )
      }
    }
  } finally {
    uploading.value = false
    uploadingText.value = ''
  }
  await loadList(true)
  if (lastId) {
    const target = items.value.find((item) => item.id === lastId)
    if (target) await openDetail(target)
  }
}

async function removeMaterial(item: MaterialItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除素材「${item.name}」？将清理原文件、抽帧与分析缓存，不可恢复；若该素材画面已被保存的分镜引用，对应背景帧会保留。`,
      '删除素材',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const res = await deleteMaterial(item.id)
    const keptCount = res.assets_kept?.length || 0
    ElMessage.success(
      keptCount
        ? `素材已删除；已保存分镜引用的 ${keptCount} 个背景帧已保留`
        : '素材已删除',
    )
    if (activeId.value === item.id) {
      drawerVisible.value = false
      resetDetailState()
    }
    await loadList(true)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

function removeFromDrawer(): void {
  const material = detail.value?.material
  if (material) void removeMaterial(material)
}

async function batchAnalyzeSelected(): Promise<void> {
  const targets = batchSelectedUnanalyzed.value
  if (!targets.length || batchBusy.value) return
  batchRunning.value = true
  let done = 0
  let failed = 0
  try {
    for (let index = 0; index < targets.length; index += 1) {
      const item = targets[index]
      batchActionText.value = `正在批量分析 ${index + 1}/${targets.length}：${item.name}`
      try {
        await analyzeMaterial(item.id, false)
        done += 1
      } catch (error) {
        failed += 1
        ElMessage.error(
          `「${item.name}」分析失败：${error instanceof Error ? error.message : '未知错误'}`,
        )
      }
    }
    if (done) {
      ElMessage.success(
        `批量分析完成：成功 ${done} 个${failed ? `，失败 ${failed} 个` : ''}`,
      )
    } else if (failed) {
      ElMessage.warning(`批量分析未成功，失败 ${failed} 个，请查看错误提示`)
    }
  } finally {
    batchRunning.value = false
    batchActionText.value = ''
  }
  await loadList(true)
}

async function batchQualitySelected(): Promise<void> {
  const targets = batchSelectedVideos.value
  if (!targets.length || batchBusy.value) return
  try {
    await ElMessageBox.confirm(
      `将对选中的 ${targets.length} 个视频素材依次做 AI 内容质量评估（钩子/卖点/文案/视觉/节奏/CTA），会消耗视觉模型额度，耗时随素材数量增加，是否继续？`,
      '批量 AI 内容质量评估',
      {
        type: 'warning',
        confirmButtonText: `开始评估（${targets.length}）`,
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  batchRunning.value = true
  let done = 0
  let failed = 0
  try {
    for (let index = 0; index < targets.length; index += 1) {
      const item = targets[index]
      batchActionText.value = `正在批量 AI 评估 ${index + 1}/${targets.length}：${item.name}`
      try {
        await runQualityReview(item.id)
        done += 1
      } catch (error) {
        failed += 1
        ElMessage.error(
          `「${item.name}」AI 评估失败：${error instanceof Error ? error.message : '未知错误'}`,
        )
      }
    }
    if (done) {
      ElMessage.success(
        `批量 AI 评估完成：成功 ${done} 个${failed ? `，失败 ${failed} 个` : ''}`,
      )
    } else if (failed) {
      ElMessage.warning(`批量 AI 评估未成功，失败 ${failed} 个，请查看错误提示`)
    }
  } finally {
    batchRunning.value = false
    batchActionText.value = ''
  }
  await loadList(true)
}

async function batchDeleteSelected(): Promise<void> {
  const targets = batchSelectedDeletable.value
  if (!targets.length || batchBusy.value) return
  const readonlyCount = batchSelectedReadonlyCount.value
  const previewNames =
    targets
      .slice(0, 5)
      .map((item) => `「${item.name}」`)
      .join('、') + (targets.length > 5 ? ' 等' : '')
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${targets.length} 个上传素材（${previewNames}）？将清理原文件、抽帧与分析缓存，不可恢复；若素材画面已被保存分镜引用，对应背景帧会保留。${
        readonlyCount ? `已选中的 ${readonlyCount} 个渲染成片为只读，将自动跳过。` : ''
      }`,
      '批量删除素材',
      {
        type: 'warning',
        confirmButtonText: `删除 ${targets.length} 个`,
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  batchRunning.value = true
  let done = 0
  let failed = 0
  let keptTotal = 0
  try {
    for (let index = 0; index < targets.length; index += 1) {
      const item = targets[index]
      batchActionText.value = `正在批量删除 ${index + 1}/${targets.length}：${item.name}`
      try {
        const res = await deleteMaterial(item.id)
        done += 1
        keptTotal += res.assets_kept?.length || 0
        if (activeId.value === item.id) {
          drawerVisible.value = false
          resetDetailState()
        }
      } catch (error) {
        failed += 1
        ElMessage.error(
          `「${item.name}」删除失败：${error instanceof Error ? error.message : '未知错误'}`,
        )
      }
    }
    if (done) {
      ElMessage.success(
        `批量删除完成：成功 ${done} 个${failed ? `，失败 ${failed} 个` : ''}${
          keptTotal ? `；已保留 ${keptTotal} 个分镜引用的背景帧` : ''
        }`,
      )
    } else if (failed) {
      ElMessage.warning(`批量删除未成功，失败 ${failed} 个，请查看错误提示`)
    }
  } finally {
    batchRunning.value = false
    batchActionText.value = ''
  }
  batchSelectedIds.value = []
  await loadList(true)
}

function parseDraft(): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(draftText.value) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      ElMessage.warning('分镜 JSON 必须是一个对象')
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    ElMessage.warning('分镜 JSON 格式不正确，请检查括号与引号')
    return null
  }
}

function resetDraft(): void {
  const draft = detail.value?.analysis?.storyboard_draft
  draftText.value = draft ? JSON.stringify(draft, null, 2) : ''
  syncDraftScenes()
  renderResult.value = null
  renderError.value = ''
  savedStoryboardName.value = ''
}

async function copyText(text: string, successText: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(successText)
  } catch {
    ElMessage.warning('复制失败，请手动选中文本复制')
  }
}

async function copyDraft(): Promise<void> {
  if (!draftText.value) return
  await copyText(draftText.value, '已复制分镜 JSON')
}

/** 生成 Markdown 体检报告（复制给同事或贴进飞书/文档） */
function buildReportText(): string {
  const current = detail.value
  const analysis = current?.analysis
  if (!current || !analysis) return ''
  const lines: string[] = [
    `# 素材体检报告 · ${current.material.name}`,
    '',
    `- 来源：${
      current.material.source === 'render'
        ? `渲染成片${current.material.job_id ? `（${current.material.job_id}）` : ''}`
        : '上传素材'
    }`,
    `- 综合评分：${analysis.score} 分（${analysis.grade}）`,
    `- 分析时间：${formatTime(analysis.analyzed_at)} · 耗时 ${analysis.elapsed_sec.toFixed(1)}s`,
  ]
  if (currentPlatformCheck.value) {
    const gate = currentPlatformCheck.value
    lines.push(
      '',
      `## 上传准入判定 · ${gate.label}`,
      `- 结论：${gate.status_label}（${gate.can_upload ? '可上传' : '暂不能上传'}）`,
      `- 说明：${gate.summary}`,
      `- 平台要求：${platformRequirement(gate)}`,
    )
    if (gate.blockers.length) {
      lines.push('', '### 阻断项')
      for (const item of gate.blockers) {
        lines.push(`- [${item.category_label}] ${item.title}：${item.detail}；建议：${item.advice}`)
      }
    }
    if (gate.warnings.length) {
      lines.push('', '### 建议优化')
      for (const item of gate.warnings) {
        lines.push(`- [${item.category_label}] ${item.title}：${item.detail}；建议：${item.advice}`)
      }
    }
    lines.push(`- 脚本合规扫描：${gate.content_scan.message}`)
  }
  if (analysis.ai_compliance) {
    const review = analysis.ai_compliance
    lines.push(
      '',
      '## AI 画面合规审查',
      `- 风险等级：${review.risk_label} · 合规评分 ${review.compliance_score} 分 · 抽检 ${review.frame_count} 帧`,
      `- 结论：${review.summary}`,
    )
    if (review.issues.length) {
      for (const issue of review.issues) {
        const level = issue.severity === 'error' ? '高风险' : issue.severity === 'warn' ? '中风险' : '提示'
        lines.push(`- [${level}] ${issue.title}：${issue.evidence}；建议：${issue.advice}`)
      }
    }
  }
  lines.push('', '## 维度评分',
    ...analysis.dimensions.map((dim) => `- ${dim.label}：${dim.score} 分（${dim.detail}）`),
  )
  if (analysis.issues.length) {
    lines.push('', '## 问题')
    for (const issue of analysis.issues) {
      const level = issue.level === 'error' ? '严重' : issue.level === 'warn' ? '提醒' : '提示'
      lines.push(`- [${level}] ${issue.text}`)
    }
  }
  if (analysis.suggestions.length) {
    lines.push('', '## 优化建议')
    for (const tip of analysis.suggestions) lines.push(`- ${tip}`)
  }
  lines.push('', '## 规格参数')
  for (const row of metrics.value) lines.push(`- ${row.label}：${row.value}`)
  if (analysis.validation.checks.length) {
    lines.push('', '## 校验明细')
    for (const check of analysis.validation.checks) {
      lines.push(`- ${check.ok ? '通过' : '异常'} · ${check.name}：${check.detail}`)
    }
  }
  return lines.join('\n')
}

async function runAiReview(): Promise<void> {
  const id = activeId.value
  if (!id || aiReviewing.value || aiFixing.value) return
  aiReviewing.value = true
  try {
    const res = await aiReviewMaterial(id, { platform: selectedPlatform.value })
    if (activeId.value !== id) return
    const preservedDraft = draftText.value
    detail.value = res.detail
    // 审查只新增 AI 合规结果与准入判定，不覆盖用户在页面里尚未保存的分镜 JSON 编辑
    draftText.value = preservedDraft
    prefetchDetailMedia(res.detail)
    const count = res.ai_compliance.issues.length
    ElMessage.success(
      count
        ? `AI 合规检测完成：发现 ${count} 条风险提示，可在下方查看并让 AI 修改`
        : 'AI 合规检测完成：未发现明显合规风险',
    )
    await loadList(true)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : 'AI 合规检测失败')
  } finally {
    aiReviewing.value = false
  }
}

async function runAiFix(options?: {
  instruction?: string
  issueIds?: string[]
  key?: string
}): Promise<void> {
  const id = activeId.value
  if (!id || aiFixing.value || !detail.value?.analysis) return
  if (!detail.value.analysis.storyboard_renderable) {
    ElMessage.warning('当前分镜草稿存在待修正项，请先在下方分镜还原区处理后再自动修复')
    return
  }
  aiFixing.value = true
  fixingKey.value = options?.key || 'global'
  aiFixSummary.value = ''
  aiFixChanges.value = []
  aiFixNotes.value = []
  aiFixError.value = ''
  try {
    const res = await aiFixMaterial(id, {
      platform: selectedPlatform.value,
      instruction: options?.instruction || '',
      issue_ids: options?.issueIds || [],
    })
    if (activeId.value !== id) return
    applyDetail(res.detail)
    renderResult.value = null
    renderError.value = ''
    aiFixSummary.value = res.summary
    aiFixChanges.value = res.changes || []
    aiFixNotes.value = res.notes || []
    if (res.ai_called) {
      ElMessage.success(
        `AI 已修改分镜草稿${res.changes.length ? `（${res.changes.length} 项）` : ''}，请重新渲染生成新成片`,
      )
    } else {
      ElMessage.success(res.summary || '已自动修复并写回分镜草稿')
    }
    await loadList(true)
  } catch (error) {
    const message = error instanceof Error ? error.message : 'AI 自动修复失败'
    aiFixError.value = message
    ElMessage.error(message)
  } finally {
    aiFixing.value = false
    fixingKey.value = ''
  }
}

async function copyReport(): Promise<void> {
  const text = buildReportText()
  if (!text) return
  await copyText(text, '已复制 Markdown 体检报告')
}

async function saveDraft(): Promise<void> {
  const id = activeId.value
  const storyboard = parseDraft()
  if (!id || !storyboard) return
  const fallbackName = String(
    storyboard.name || detail.value?.analysis?.storyboard_draft?.name || '',
  ).trim()
  let targetName = fallbackName
  try {
    const answer = await ElMessageBox.prompt(
      '保存到 config/video_render/storyboards/；同名会自动追加序号，可在「视频渲染」中继续批量出片。',
      '保存为分镜',
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: fallbackName,
        inputPlaceholder: '分镜名称（留空用草稿名称）',
        inputValidator: (value: string) => {
          if (String(value || '').trim().length > 40) return '分镜名称不超过 40 个字'
          return true
        },
      },
    )
    targetName = String(answer.value || '').trim()
  } catch {
    return
  }
  saving.value = true
  try {
    const res = await saveMaterialStoryboard(id, { name: targetName, storyboard })
    savedStoryboardName.value = res.name
    ElMessage.success(`已保存为「${res.name}」，可在「视频渲染」中批量出片`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存分镜失败')
  } finally {
    saving.value = false
  }
}

async function renderDraft(): Promise<void> {
  const storyboard = parseDraft()
  if (!storyboard) return
  rendering.value = true
  renderError.value = ''
  renderResult.value = null
  try {
    const res = await renderMaterialStoryboard(storyboard)
    renderResult.value = res
    const first = res.items[0]
    if (res.ok) {
      ElMessage.success('渲染完成，成片已通过校验并进入素材库')
    } else {
      ElMessage.warning(`渲染完成但校验未通过：${first?.error || '请查看校验明细'}`)
    }
    await loadList(true)
  } catch (error) {
    renderError.value = error instanceof Error ? error.message : '分镜渲染失败'
    ElMessage.error(renderError.value)
  } finally {
    rendering.value = false
  }
}

async function downloadAsset(path: string, filename: string): Promise<void> {
  try {
    const blob = await fetchMaterialBlob(path)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename || 'material'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 2000)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '下载失败')
  }
}

function openInStudio(): void {
  if (!savedStoryboardName.value) return
  const name = savedStoryboardName.value
  drawerVisible.value = false
  void router.push({ path: '/video-studio', query: { template: name } })
}

function onDrawerClosed(): void {
  detailLoading.value = false
  detailError.value = ''
  detail.value = null
  draftText.value = ''
  renderResult.value = null
  renderError.value = ''
  savedStoryboardName.value = ''
  pendingAnalyzeId.value = ''
  resetAiFixState()
}

watch(
  filteredItems,
  (list) => {
    for (const item of list) {
      if (item.thumbnail_url) void ensureMedia(item.thumbnail_url)
    }
  },
  { immediate: true },
)

watch(overviewDays, () => {
  void loadOverview()
})

watch(activeTab, (tab) => {
  if (tab === 'overview' && !overview.value && !overviewLoading.value) void loadOverview()
})

onMounted(() => {
  void loadList()
  void loadOverview()
})

onBeforeUnmount(() => {
  disposeMedia()
})
</script>

<template>
  <div class="settings-view materials-view" v-loading="loading && !loaded">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>素材分析</h1>
          <p v-if="loadError && !loaded">素材库加载失败</p>
          <p v-else-if="!loaded">正在加载素材库…</p>
          <p v-else>
            共 {{ summary.total }} 个素材 · 渲染成片 {{ summary.render }} 个 · 上传 {{ summary.upload }} 个 ·
            视频/图片素材规格、画面、音频、节奏体检，并可一键还原分镜继续渲染
          </p>
        </div>
        <div class="page-actions">
          <el-button
            v-if="unanalyzedCount > 0"
            :icon="DataAnalysis"
            :loading="batchAnalyzing"
            :disabled="analyzing || uploading || batchRunning"
            @click="analyzeAllPending"
          >
            分析未分析（{{ unanalyzedCount }}）
          </el-button>
          <el-button :loading="refreshing" @click="loadList(true)">
            <el-icon><Refresh /></el-icon>刷新
          </el-button>
          <el-button type="primary" :icon="UploadFilled" :loading="uploading" @click="pickFiles">
            上传素材
          </el-button>
          <input
            ref="fileInput"
            type="file"
            class="material-file-input"
            accept="video/*,image/*"
            multiple
            @change="onFilesPicked"
          >
        </div>
      </header>

      <div v-if="uploading || batchAnalyzing || batchRunning" class="material-upload-banner" role="status">
        <el-icon class="is-loading"><Refresh /></el-icon>
        <span>
          {{
            uploading
              ? (uploadingText || '正在上传并分析素材…')
              : batchAnalyzing
                ? batchProgress
                : batchActionText || '正在批量处理素材…'
          }}
        </span>
      </div>

      <div v-if="loading && !loaded" class="list-panel">
        <AsyncState variant="loading" title="正在加载素材库…" />
      </div>
      <div v-else-if="loadError && !loaded" class="list-panel">
        <AsyncState
          variant="error"
          title="素材库加载失败"
          :description="loadError"
          @retry="loadList()"
        />
      </div>
      <template v-else>
        <div class="material-tabs" role="tablist">
          <button
            type="button"
            class="material-tab"
            :class="{ active: activeTab === 'overview' }"
            @click="activeTab = 'overview'"
          >
            效果总览
            <span class="material-tab-hint">素材 × 投放效果</span>
          </button>
          <button
            type="button"
            class="material-tab"
            :class="{ active: activeTab === 'library' }"
            @click="activeTab = 'library'"
          >
            素材库
            <span class="material-tab-hint">{{ summary.total }} 条</span>
          </button>
        </div>

        <!-- ================= 效果总览：分析主功能 ================= -->
        <section v-if="activeTab === 'overview'" class="overview-pane">
          <div v-if="overviewLoading && !overview" class="list-panel">
            <AsyncState variant="loading" title="正在汇总投放效果…" description="聚合在投创意效果与素材体检分" />
          </div>
          <div v-else-if="overviewError" class="list-panel">
            <AsyncState
              variant="error"
              :title="overviewError"
              description="请确认数据库中有投放数据（ad_stat）后重试"
            />
            <div class="overview-retry">
              <el-button size="small" @click="loadOverview">重试</el-button>
            </div>
          </div>
          <template v-else-if="overview">
            <div class="overview-toolbar">
              <el-radio-group v-model="overviewDays" size="small">
                <el-radio-button :value="7">近 7 天</el-radio-button>
                <el-radio-button :value="30">近 30 天</el-radio-button>
              </el-radio-group>
              <span class="overview-range muted">
                {{ overview.date_start }} ~ {{ overview.date_end }} · 榜单门槛消耗 ≥{{ overview.min_cost_for_rank }} 元
              </span>
              <el-button size="small" :icon="Refresh" :loading="overviewLoading" class="toolbar-end" @click="loadOverview">
                刷新
              </el-button>
            </div>

            <div class="overview-grid">
              <div class="overview-card overview-quadrant">
                <h3 class="overview-title">
                  素材四象限
                  <span class="md-section-hint">X 内容分（未评估回退体检分）· Y ROI · 气泡=消耗</span>
                </h3>
                <EChart :option="quadrantOption" height="300px" />
                <div class="quadrant-legend">
                  <div
                    v-for="(meta, key) in QUADRANT_META"
                    :key="key"
                    class="quadrant-item"
                    :class="meta.tone"
                  >
                    <strong>{{ meta.label }} · {{ overview.quadrants[key]?.count || 0 }}</strong>
                    <span>{{ meta.action }}</span>
                  </div>
                </div>
              </div>

              <div class="overview-card">
                <h3 class="overview-title">高效素材共性</h3>
                <template v-if="patterns?.ok">
                  <p class="patterns-brief">{{ patterns.brief }}</p>
                  <div class="patterns-facts">
                    <span v-for="(count, type) in patterns.patterns.video_types" :key="type">
                      {{ type }} ×{{ count }}
                    </span>
                    <span v-if="patterns.patterns.creative_duration_median">
                      时长中位 {{ patterns.patterns.creative_duration_median }}s
                    </span>
                    <span v-if="patterns.patterns.shot_count_mean">
                      平均 {{ patterns.patterns.shot_count_mean }} 镜
                    </span>
                    <span v-if="patterns.patterns.cpl_median">
                      CPL 中位 ¥{{ patterns.patterns.cpl_median }}
                    </span>
                  </div>
                  <el-button type="primary" size="small" class="patterns-generate" @click="generateFromPatterns">
                    照此特征生成新素材
                  </el-button>
                  <el-button
                    size="small"
                    class="patterns-generate"
                    :loading="patternsSaving"
                    title="沉淀为知识库条目：对话里问「高效素材有什么共性」会直接引用这份结论"
                    @click="savePatternsAsKnowledge"
                  >
                    沉淀为知识
                  </el-button>
                </template>
                <p v-else class="md-muted">{{ patterns?.reason || '窗口内暂无满足消耗门槛的创意' }}</p>
              </div>
            </div>

            <div v-if="lifecycle" class="overview-card">
              <h3 class="overview-title">
                素材健康度
                <span class="md-section-hint">
                  起量期 vs 近 3 天 · 衰减 ≥{{ Math.round(lifecycle.decay_thresholds.warn * 100) }}% 进入衰退
                </span>
              </h3>
              <div class="lifecycle-stages">
                <span
                  v-for="(label, stage) in { new: '新品期', stable: '稳定期', declining: '衰退期', exhausted: '待换新' }"
                  :key="stage"
                  class="lifecycle-stage"
                  :class="STAGE_TONE[stage]"
                >
                  {{ label }} <b>{{ lifecycle.summary[stage] || 0 }}</b>
                </span>
              </div>
              <div v-if="lifecycle.need_refresh.length" class="lifecycle-list">
                <div
                  v-for="entry in lifecycle.need_refresh.slice(0, 6)"
                  :key="entry.creative_id"
                  class="lifecycle-row"
                  :class="{ clickable: entry.linked }"
                  @click="entry.linked && entry.material_id && openOverviewMaterial(entry.material_id)"
                >
                  <span class="rank-name" :title="entry.creative_title || entry.title">
                    {{ entry.creative_title || entry.title }}
                  </span>
                  <span class="rank-metrics">
                    ROI {{ entry.launch.roi }} → <b :class="STAGE_TONE[entry.stage]">{{ entry.recent.roi }}</b>
                    <template v-if="entry.roi_decay !== null"> · 衰减 {{ Math.round(entry.roi_decay * 100) }}%</template>
                    <template v-if="entry.days_to_floor"> · 约 {{ entry.days_to_floor }} 天触线</template>
                  </span>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    @click.stop="generateRefresh(entry.brief)"
                  >
                    照特征换新
                  </el-button>
                  <el-button
                    size="small"
                    type="warning"
                    plain
                    @click.stop="markReplaced(entry)"
                    title="新创意投放后在这里登记替换关系，系统会在满 7 个投放日时自动对比新旧表现并写通知"
                  >
                    登记换新替换
                  </el-button>
                </div>
              </div>
              <p v-else class="md-muted">没有处于衰退期的素材。</p>
            </div>

            <div class="overview-grid two">
              <div class="overview-card">
                <h3 class="overview-title">
                  效果 TOP 5
                  <span class="md-section-hint">按 ROI 降序</span>
                </h3>
                <div
                  v-for="entry in overview.top"
                  :key="entry.creative_id"
                  class="rank-row"
                  :class="{ clickable: entry.linked }"
                  @click="entry.linked && openOverviewMaterial(entry.material_id)"
                >
                  <span class="rank-name" :title="entry.creative_title || entry.title">
                    {{ entry.creative_title || entry.title }}
                  </span>
                  <span class="rank-metrics">
                    ROI <b>{{ entry.roi ?? '—' }}</b> · CPL ¥{{ entry.cpl ?? '—' }} · 消耗 ¥{{ Math.round(entry.cost) }}
                  </span>
                  <span
                    v-if="sampleHint(entry)"
                    class="rank-score pending sample"
                    :title="`当前数据量下排名不可靠：${sampleHint(entry)}`"
                  >⚠</span>
                  <span
                    v-if="entry.quality_score ?? entry.score"
                    class="rank-score"
                    :class="gradeClass(entry.content_grade || entry.grade)"
                    :title="entry.content_score !== null && entry.content_score !== undefined ? `内容分 ${entry.content_score}（技术体检 ${entry.score ?? '—'}）` : `技术体检 ${entry.score}`"
                  >{{ entry.quality_score ?? entry.score }}</span>
                  <span v-else class="rank-score pending">未关联</span>
                </div>
                <p v-if="!overview.top.length" class="md-muted">窗口内没有满足消耗门槛的创意</p>
              </div>

              <div class="overview-card">
                <h3 class="overview-title">
                  待优化 BOTTOM 5
                  <span class="md-section-hint">按 ROI 升序，优先处理</span>
                </h3>
                <div
                  v-for="entry in overview.bottom"
                  :key="entry.creative_id"
                  class="rank-row"
                  :class="{ clickable: entry.linked }"
                  @click="entry.linked && openOverviewMaterial(entry.material_id)"
                >
                  <span class="rank-name" :title="entry.creative_title || entry.title">
                    {{ entry.creative_title || entry.title }}
                  </span>
                  <span class="rank-metrics">
                    ROI <b>{{ entry.roi ?? '—' }}</b> · CPL ¥{{ entry.cpl ?? '—' }} · 消耗 ¥{{ Math.round(entry.cost) }}
                  </span>
                  <span
                    v-if="sampleHint(entry)"
                    class="rank-score pending sample"
                    :title="`当前数据量下排名不可靠：${sampleHint(entry)}`"
                  >⚠</span>
                  <span
                    v-if="entry.quality_score ?? entry.score"
                    class="rank-score"
                    :class="gradeClass(entry.content_grade || entry.grade)"
                    :title="entry.content_score !== null && entry.content_score !== undefined ? `内容分 ${entry.content_score}（技术体检 ${entry.score ?? '—'}）` : `技术体检 ${entry.score}`"
                  >{{ entry.quality_score ?? entry.score }}</span>
                  <span v-else class="rank-score pending">未关联</span>
                </div>
                <p v-if="!overview.bottom.length" class="md-muted">窗口内没有满足消耗门槛的创意</p>
              </div>
            </div>

            <div class="overview-card">
              <h3 class="overview-title">
                待处理素材
                <span class="md-section-hint">未分析 / 评级偏弱 / 上传被阻断</span>
                <el-button
                  v-if="pendingItems.length"
                  class="md-title-action"
                  size="small"
                  @click="activeTab = 'library'"
                >
                  去素材库处理
                </el-button>
              </h3>
              <p v-if="!pendingItems.length" class="md-muted">没有待处理素材，一切正常。</p>
              <div v-else class="pending-list">
                <button
                  v-for="item in pendingItems.slice(0, 8)"
                  :key="item.id"
                  type="button"
                  class="pending-row"
                  @click="openDetail(item)"
                >
                  <span class="rank-name">{{ item.name }}</span>
                  <span class="rank-metrics muted">
                    {{ !item.analyzed ? '未分析' : item.grade || '—' }}
                    {{ item.upload_status === 'blocked' ? ' · 上传被阻断' : '' }}
                  </span>
                </button>
              </div>
            </div>

            <p class="overview-note muted">
              分数口径：优先使用 AI 内容质量分（钩子/卖点/文案/视觉/节奏/CTA），未评估的素材回退技术体检分。统计口径：{{ overview.summary.creatives_with_cost }} 个在投创意，其中
              {{ overview.summary.linked }} 个已关联素材（绑定后参与四象限与对比）。
              未关联的创意可在「素材库 → 素材详情 → 投放效果」中绑定。
            </p>
          </template>
        </section>

        <!-- ================= 素材库（原有能力 + 增强） ================= -->
        <template v-else>
          <div class="material-stats">
            <div v-for="card in statCards" :key="card.label" class="material-stat">
              <span class="material-stat-label">{{ card.label }}</span>
              <strong class="material-stat-value">{{ card.value }}</strong>
              <span class="material-stat-sub">{{ card.sub }}</span>
            </div>
          </div>

          <div class="list-toolbar material-toolbar">
            <div class="material-toolbar-main">
              <el-input
                v-model="keyword"
                clearable
                placeholder="搜索素材文件名"
                class="list-search material-search"
              >
                <template #prefix><el-icon><Search /></el-icon></template>
              </el-input>
              <div class="material-filters">
                <el-select v-model="sourceFilter" class="list-filter">
                  <el-option label="全部来源" value="all" />
                  <el-option label="渲染成片" value="render" />
                  <el-option label="上传素材" value="upload" />
                </el-select>
                <el-select v-model="kindFilter" class="list-filter">
                  <el-option label="全部类型" value="all" />
                  <el-option label="视频" value="video" />
                  <el-option label="图片" value="image" />
                </el-select>
                <el-select v-model="gradeFilter" class="list-filter">
                  <el-option label="全部评级" value="all" />
                  <el-option label="优秀/良好" value="good" />
                  <el-option label="一般" value="fair" />
                  <el-option label="偏弱" value="weak" />
                  <el-option label="未分析" value="unanalyzed" />
                </el-select>
                <el-select v-model="linkedFilter" class="list-filter">
                  <el-option label="关联状态" value="all" />
                  <el-option label="已关联创意" value="linked" />
                  <el-option label="未关联" value="unlinked" />
                </el-select>
                <el-select v-model="sortBy" class="list-filter">
                  <el-option label="按时间" value="time" />
                  <el-option label="按体检分" value="score" />
                  <el-option label="按 ROI" value="roi" />
                  <el-option label="按消耗" value="cost" />
                </el-select>
              </div>
            </div>
            <div class="material-toolbar-tail">
              <el-button
                size="small"
                class="toolbar-end"
                :plain="batchMode"
                :type="batchMode ? 'primary' : undefined"
                @click="toggleBatchMode"
              >
                {{ batchMode ? '退出批量' : '批量管理' }}
              </el-button>
              <el-button
                size="small"
                class="toolbar-end"
                :disabled="compareIds.length < 2"
                @click="compareVisible = true"
              >
                对比（{{ compareIds.length }}）
              </el-button>
              <span class="toolbar-end material-hint">
                视频 ≤ {{ Math.round(limits.max_video_bytes / 1024 / 1024) }}MB / {{ limits.max_video_duration_sec }}s ·
                图片 ≤ {{ Math.round(limits.max_image_bytes / 1024 / 1024) }}MB
              </span>
            </div>
          </div>

          <div v-if="batchMode" class="batch-bar">
            <div class="batch-bar-info">
              <el-checkbox
                :model-value="batchAllSelected"
                :indeterminate="batchSomeSelected"
                :disabled="!sortedItems.length || batchBusy"
                @change="toggleBatchSelectAll"
              >
                全选当前（{{ sortedItems.length }}）
              </el-checkbox>
              <span class="batch-count">
                已选 <strong>{{ batchSelectedMaterials.length }}</strong> 项
                <template v-if="batchSelectedReadonlyCount">
                  · {{ batchSelectedReadonlyCount }} 个成片只读（删除时跳过）
                </template>
              </span>
            </div>
            <div class="batch-bar-actions">
              <el-button
                size="small"
                :disabled="!batchSelectedMaterials.length || batchBusy"
                @click="clearBatchSelection"
              >
                取消选择
              </el-button>
              <el-button
                size="small"
                :disabled="!batchSelectedUnanalyzed.length || batchBusy"
                @click="batchAnalyzeSelected"
              >
                批量分析{{ batchSelectedUnanalyzed.length ? `（${batchSelectedUnanalyzed.length}）` : '' }}
              </el-button>
              <el-button
                size="small"
                type="primary"
                plain
                :disabled="!batchSelectedVideos.length || batchBusy"
                @click="batchQualitySelected"
              >
                批量 AI 评估{{ batchSelectedVideos.length ? `（${batchSelectedVideos.length}）` : '' }}
              </el-button>
              <el-button
                size="small"
                type="danger"
                plain
                :disabled="!batchSelectedDeletable.length || batchBusy"
                @click="batchDeleteSelected"
              >
                批量删除{{ batchSelectedDeletable.length ? `（${batchSelectedDeletable.length}）` : '' }}
              </el-button>
            </div>
          </div>

          <div v-if="!sortedItems.length" class="list-panel">
            <AsyncState
              variant="empty"
              :title="items.length ? '没有匹配的素材' : '暂无素材'"
              :description="
                items.length
                  ? '换个关键词，或调整来源/类型/评级筛选试试。'
                  : '点击右上角「上传素材」上传视频或图片；在「视频工坊」生成成片后也会自动出现在这里。'
              "
            />
          </div>

          <div v-else class="material-grid">
            <article
              v-for="item in sortedItems"
              :key="item.id"
              class="material-card"
              :class="{
                active: drawerVisible && activeId === item.id,
                selected: batchMode && isBatchSelected(item.id),
                'batch-mode': batchMode,
              }"
              @click="onMaterialCardClick(item)"
            >
            <div class="material-thumb" :class="item.kind">
              <button
                v-if="batchMode"
                type="button"
                class="material-select-mark"
                :class="{ checked: isBatchSelected(item.id) }"
                :aria-label="isBatchSelected(item.id) ? '取消选择素材' : '选择素材'"
                @click.stop="toggleBatchSelect(item.id)"
              >
                <el-icon v-if="isBatchSelected(item.id)"><CircleCheck /></el-icon>
              </button>
              <img
                v-if="item.thumbnail_url && mediaUrls[item.thumbnail_url]"
                :src="mediaUrls[item.thumbnail_url]"
                :alt="item.name"
                loading="lazy"
              >
              <div v-else class="material-thumb-placeholder">
                <el-icon :size="30"><VideoCamera v-if="item.kind === 'video'" /><Picture v-else /></el-icon>
                <span>{{ item.analyzed ? '暂无缩略图' : '点击分析素材' }}</span>
              </div>
              <span class="material-chip kind">
                {{ item.kind === 'video' ? '视频' : '图片' }}
              </span>
              <span v-if="item.source === 'render'" class="material-chip source">渲染成片</span>
              <span v-if="item.kind === 'video' && item.upload_label" class="material-chip upload" :class="uploadStatusClass(item.upload_status)" :title="item.upload_summary || item.upload_label">
                {{ item.upload_label }}
              </span>
              <span v-if="item.kind === 'video' && item.duration" class="material-chip duration">
                {{ formatDuration(item.duration) }}
              </span>
              <span
                v-if="perfByMaterial.get(item.id)?.roi !== undefined && perfByMaterial.get(item.id)?.roi !== null"
                class="material-chip roi"
                :title="`关联创意 ROI ${perfByMaterial.get(item.id)?.roi} · 消耗 ¥${Math.round(perfByMaterial.get(item.id)?.cost || 0)}`"
              >
                ROI {{ perfByMaterial.get(item.id)?.roi }}
              </span>
            </div>

            <div class="material-body">
              <div class="material-name-row">
                <span class="material-name" :title="item.name">{{ item.name }}</span>
                <span
                  v-if="item.score !== null"
                  class="material-score"
                  :class="gradeClass(item.grade)"
                  :title="`${item.score} 分 · ${item.grade}`"
                >
                  {{ item.score }}<small>{{ item.grade }}</small>
                </span>
                <span v-else class="material-score pending">未分析</span>
                <span
                  v-if="item.content_score !== null && item.content_score !== undefined"
                  class="material-score content"
                  :title="`AI 内容质量 ${item.content_score} 分（${item.content_grade || '—'}）：钩子/卖点/文案/视觉/节奏/CTA`"
                >
                  内{{ item.content_score }}<small>{{ item.content_grade || '' }}</small>
                </span>
              </div>
              <p class="material-meta">
                {{ item.width && item.height ? `${item.width}×${item.height}` : '规格待分析' }}
                <template v-if="item.kind === 'video' && item.fps"> · {{ item.fps }}fps</template>
                · {{ formatSize(item.size_bytes) }}
                <template v-if="item.creative_title"> · 关联「{{ item.creative_title }}」</template>
              </p>
              <div class="material-foot">
                <span class="material-time">{{ formatTime(item.created_at) }}</span>
                <div class="material-card-actions" v-if="!batchMode" @click.stop>
                  <label class="row-action compare-toggle" :class="{ checked: compareIds.includes(item.id) }">
                    <input
                      type="checkbox"
                      :checked="compareIds.includes(item.id)"
                      @change="toggleCompare(item.id)"
                    />
                    对比
                  </label>
                  <button class="row-action pill" type="button" @click="openDetail(item)">查看</button>
                  <button
                    v-if="!item.analyzed"
                    class="row-action pill"
                    type="button"
                    :disabled="analyzingId === item.id"
                    @click="analyzeFromCard(item)"
                  >
                    {{ analyzingId === item.id ? '分析中…' : '分析' }}
                  </button>
                  <button
                    v-if="!item.readonly"
                    class="row-action danger"
                    type="button"
                    @click="removeMaterial(item)"
                  >
                    删除
                  </button>
                </div>
              </div>
            </div>
          </article>
          </div>
        </template>
      </template>
    </div>

    <!-- 素材对比：最多 3 条并排看体检维度与关联效果 -->
    <el-dialog v-model="compareVisible" title="素材对比" width="860px" append-to-body>
      <div v-if="compareItems.length < 2" class="md-muted">请先在素材库勾选至少 2 条素材。</div>
      <div v-if="abPair" class="ab-bar">
        <el-button size="small" type="primary" plain :loading="abLoading" @click="runAbVerdict">
          A/B 显著性判定（{{ abPair[0].creative_title || abPair[0].name }} vs {{ abPair[1].creative_title || abPair[1].name }}）
        </el-button>
      </div>
      <div v-if="abResult" class="ab-result" :class="{ significant: abResult.significant }">
        <button
          type="button"
          class="ab-close"
          aria-label="关闭 A/B 判定结果"
          @click="abResult = null"
        >×</button>
        <p class="ab-conclusion">{{ abResult.conclusion }}</p>
        <div class="ab-tests">
          <div v-for="test in abResult.tests" :key="test.key" class="ab-test">
            <span class="ab-test-label">{{ test.label }}</span>
            <span v-if="test.testable">
              p = {{ test.p_value }}
              <el-tag
                size="small"
                :type="test.significant ? 'danger' : 'info'"
                effect="light"
              >
                {{ test.significant ? `显著·${test.better} 更优` : '无显著差异' }}
              </el-tag>
              <span v-if="test.additional_cost_hint && test.additional_cost_hint > 0" class="muted">
                约再跑 ¥{{ test.additional_cost_hint }} 可判定
              </span>
            </span>
            <span v-else class="muted">{{ test.note }}</span>
          </div>
        </div>
        <p class="muted ab-note">显著性水平 α=0.05（双侧 z 检验）；判定只看 CTR/CVR 比例指标，ROI 受客单价影响仅作参考</p>
      </div>
      <div v-if="compareItems.length >= 2" class="compare-table">
        <div class="compare-col compare-head">
          <div class="compare-cell compare-corner">维度</div>
          <div class="compare-cell">体检分</div>
          <div class="compare-cell">评级</div>
          <div class="compare-cell">时长</div>
          <div class="compare-cell">分辨率</div>
          <div class="compare-cell">关联创意</div>
          <div class="compare-cell">ROI</div>
          <div class="compare-cell">操作</div>
        </div>
        <div v-for="item in compareItems" :key="item.id" class="compare-col">
          <div class="compare-cell compare-name" :title="item.name">{{ item.name }}</div>
          <div class="compare-cell"><b>{{ item.score ?? '—' }}</b></div>
          <div class="compare-cell">{{ item.grade || '未分析' }}</div>
          <div class="compare-cell">{{ item.duration ? `${item.duration}s` : '—' }}</div>
          <div class="compare-cell">
            {{ item.width && item.height ? `${item.width}×${item.height}` : '—' }}
          </div>
          <div class="compare-cell">{{ item.creative_title || (item.creative_id ? item.creative_id : '未关联') }}</div>
          <div class="compare-cell">
            {{ perfByMaterial.get(item.id)?.roi ?? '—' }}
          </div>
          <div class="compare-cell">
            <el-button link size="small" @click.stop="openDetail(item)">详情</el-button>
            <el-button link size="small" @click.stop="toggleCompare(item.id)">移除</el-button>
          </div>
        </div>
      </div>
    </el-dialog>

    <el-drawer
      v-model="drawerVisible"
      :size="drawerSize"
      :with-header="false"
      append-to-body
      class="material-drawer"
      @closed="onDrawerClosed"
    >
      <div class="md-drawer-body">
        <header class="md-drawer-head">
          <div class="md-drawer-title">
            <h2 :title="detail?.material.name || '素材详情'">
              {{ detail?.material.name || '素材详情' }}
            </h2>
            <div v-if="detail" class="md-drawer-tags">
              <el-tag size="small" effect="plain" round>
                {{ detail.material.kind === 'video' ? '视频' : '图片' }}
              </el-tag>
              <el-tag
                size="small"
                effect="plain"
                round
                :type="detail.material.source === 'render' ? 'success' : 'info'"
              >
                {{ detail.material.source === 'render' ? '渲染成片' : '上传素材' }}
              </el-tag>
              <el-tag v-if="detail.material.job_id" size="small" effect="plain" round>
                {{ detail.material.job_id }}
              </el-tag>
            </div>
          </div>
          <el-button text circle aria-label="关闭" @click="drawerVisible = false">
            <el-icon><Close /></el-icon>
          </el-button>
        </header>

        <div v-if="detailLoading" class="md-state">
          <AsyncState variant="loading" title="正在读取素材…" />
        </div>
        <div v-else-if="detailError" class="md-state">
          <AsyncState
            variant="error"
            title="素材分析失败"
            :description="detailError"
            @retry="retryAnalyze(true)"
          />
        </div>
        <div v-else-if="analyzing || (detail && !detail.analysis)" class="md-state">
          <AsyncState
            variant="loading"
            :title="analyzing ? '正在分析素材…' : '准备分析素材…'"
            description="抽取关键帧、音量检测与镜头切分通常需要几秒"
          />
        </div>
        <template v-else-if="detail && detail.analysis">
          <section class="md-section md-overview">
            <div class="md-preview" :class="detail.material.kind">
              <video
                v-if="detail.material.kind === 'video' && mediaUrls[detail.material.download_url]"
                :src="mediaUrls[detail.material.download_url]"
                controls
                playsinline
                preload="metadata"
              ></video>
              <img
                v-else-if="detail.material.kind === 'image' && mediaUrls[detail.material.download_url]"
                :src="mediaUrls[detail.material.download_url]"
                :alt="detail.material.name"
              >
              <div v-else class="md-preview-placeholder">
                <el-icon :size="28"><VideoCamera v-if="detail.material.kind === 'video'" /><Picture v-else /></el-icon>
                <span>正在加载预览…</span>
              </div>
            </div>

            <div class="md-score-card">
              <div class="md-score-ring" :style="ringStyle">
                <div class="md-score-inner">
                  <strong>{{ detail.analysis.score }}</strong>
                  <span>{{ detail.analysis.grade }}</span>
                </div>
              </div>
              <div class="md-score-side">
                <p class="md-score-headline">{{ scoreHeadline }}</p>
                <p class="md-score-sub">
                  分析于 {{ formatTime(detail.analysis.analyzed_at) }} · 耗时
                  {{ detail.analysis.elapsed_sec.toFixed(1) }}s
                </p>
                <div class="md-overview-actions">
                  <el-button size="small" :loading="analyzing" @click="retryAnalyze(true)">
                    <el-icon><Refresh /></el-icon>重新分析
                  </el-button>
                  <el-button
                    size="small"
                    :icon="Download"
                    @click="downloadAsset(detail.material.download_url, detail.material.name)"
                  >
                    下载原文件
                  </el-button>
                  <el-button size="small" :icon="DocumentCopy" @click="copyReport">
                    复制报告
                  </el-button>
                </div>
              </div>
            </div>
          </section>

          <!-- 内容质量：素材分析的主口径（AI 六维评估） -->
          <section class="md-section md-quality">
            <h3 class="md-section-title">
              内容质量
              <span class="md-section-hint">
                {{
                  aiQuality
                    ? `AI 六维评估 · 抽检 ${aiQuality.frame_count} 帧 · ${aiQuality.grade_label}`
                    : '钩子 / 卖点 / 文案 / 视觉 / 节奏 / CTA——内容本身能不能留住人、促成行动'
                }}
              </span>
              <el-button
                class="md-title-action"
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :loading="qualityReviewing"
                :disabled="detail.material.kind !== 'video'"
                @click="runQualityReviewAction"
              >
                {{ qualityReviewing ? 'AI 评估中…' : aiQuality ? '重新评估内容质量' : 'AI 评估内容质量' }}
              </el-button>
            </h3>

            <template v-if="aiQuality">
              <div class="quality-headline">
                <div class="quality-score-ring" :class="`grade-${aiQuality.grade}`">
                  <strong><RollingNumber :text="String(aiQuality.content_score)" :duration="800" /></strong>
                  <span>{{ aiQuality.grade }} · {{ aiQuality.grade_label }}</span>
                </div>
                <div class="quality-headline-main">
                  <p class="quality-summary">{{ aiQuality.summary || '—' }}</p>
                  <div v-if="aiQuality.strengths.length" class="quality-strengths">
                    <span v-for="(item, index) in aiQuality.strengths" :key="index" class="quality-chip">
                      ✓ {{ item }}
                    </span>
                  </div>
                </div>
              </div>

              <div class="md-dims quality-dims">
                <div v-for="dim in aiQuality.dimensions" :key="dim.key" class="md-dim">
                  <div class="md-dim-head">
                    <span>{{ dim.label }}</span>
                    <strong :class="scoreLevel(dim.score)">{{ dim.score }}</strong>
                  </div>
                  <div class="md-dim-bar">
                    <i :class="scoreLevel(dim.score)" :style="{ width: `${dim.score}%` }"></i>
                  </div>
                  <p v-if="dim.comment" class="md-dim-detail">{{ dim.comment }}</p>
                </div>
              </div>

              <div v-if="aiQuality.improvements.length" class="quality-improvements">
                <p class="quality-improvements-title">优先改进</p>
                <div
                  v-for="(item, index) in aiQuality.improvements"
                  :key="index"
                  class="quality-improvement"
                >
                  <span class="quality-priority" :class="item.priority">
                    {{ item.priority === 'high' ? '高' : item.priority === 'medium' ? '中' : '低' }}
                  </span>
                  <div class="quality-improvement-body">
                    <strong>{{ item.title }}</strong>
                    <p v-if="item.detail">{{ item.detail }}</p>
                  </div>
                </div>
              </div>
              <p class="quality-meta muted">
                评估于 {{ formatTime(aiQuality.reviewed_at) }} · 模型 {{ aiQuality.model || '—' }} ·
                会消耗视觉模型额度，内容未变时无需重复评估
              </p>
            </template>

            <div v-else class="quality-empty">
              <p class="md-muted">
                还没有做过内容质量评估。点击右上「AI 评估内容质量」，视觉模型会按时间轴逐帧评估
                开头钩子、卖点清晰度、文案字幕、视觉呈现、内容节奏与转化引导六个维度，
                并给出可直接执行的改进建议（需在设置中配置视觉模型）。
              </p>
            </div>
          </section>

          <!-- 投放效果：内容质量的投放验证（辅助） -->
          <section class="md-section md-performance">
            <h3 class="md-section-title">
              投放效果
              <span class="md-section-hint">
                {{
                  detail.material.creative_id
                    ? `关联创意「${detail.material.creative_title || detail.material.creative_id}」 · ${performance?.date_start || ''} ~ ${performance?.date_end || ''}`
                    : '关联投放创意后展示消耗 / 线索成本 / ROI 与环比'
                }}
              </span>
            </h3>

            <template v-if="detail.material.creative_id">
              <div v-if="perfLoading" class="md-muted">正在查询投放效果…</div>
              <div v-else-if="perfError" class="md-muted">
                {{ perfError }}
                <el-button link size="small" @click="loadPerformance(detail.material.id, detail.material.creative_id)">
                  重试
                </el-button>
              </div>
              <template v-else-if="performance">
                <div v-if="!performance.has_data" class="md-muted">
                  近 {{ performance.days }} 天该创意没有投放数据（可能已停投或未起量）。
                </div>
                <template v-else>
                  <div class="perf-kpis">
                    <div class="perf-kpi">
                      <span>消耗</span>
                      <strong>¥{{ Math.round(performance.current.cost).toLocaleString() }}</strong>
                      <em v-if="perfDelta('cost')" :class="performance.deltas.cost! >= 0 ? 'up' : 'down'">
                        {{ perfDelta('cost') }}
                      </em>
                    </div>
                    <div class="perf-kpi">
                      <span>线索</span>
                      <strong>{{ performance.current.leads }}</strong>
                      <em v-if="perfDelta('leads')" :class="performance.deltas.leads! >= 0 ? 'up' : 'down'">
                        {{ perfDelta('leads') }}
                      </em>
                    </div>
                    <div class="perf-kpi">
                      <span>线索成本</span>
                      <strong>{{ performance.current.cpl !== null ? `¥${performance.current.cpl}` : '—' }}</strong>
                      <em v-if="perfDelta('cpl')" :class="(performance.deltas.cpl ?? 0) <= 0 ? 'up' : 'down'">
                        {{ perfDelta('cpl') }}
                      </em>
                    </div>
                    <div class="perf-kpi">
                      <span>点击率</span>
                      <strong>{{ performance.current.ctr !== null ? `${(performance.current.ctr * 100).toFixed(2)}%` : '—' }}</strong>
                    </div>
                    <div class="perf-kpi">
                      <span>ROI</span>
                      <strong>{{ performance.current.roi ?? '—' }}</strong>
                      <em v-if="perfDelta('roi')" :class="(performance.deltas.roi ?? 0) >= 0 ? 'up' : 'down'">
                        {{ perfDelta('roi') }}
                      </em>
                    </div>
                  </div>
                  <p class="perf-period muted">环比参照期：{{ performance.previous_period }}</p>
                  <EChart v-if="perfTrendOption" :option="perfTrendOption" height="160px" />
                  <div v-if="performance.anomalies.length" class="perf-anomalies">
                    <div v-for="(item, index) in performance.anomalies.slice(0, 4)" :key="index" class="perf-anomaly">
                      ⚠ {{ item.metric_name || item.metric }}：{{ item.object }} 当前
                      {{ item.value }}（阈值 {{ item.threshold_op === 'gt' ? '>' : '<' }} {{ item.threshold }}）
                    </div>
                  </div>
                </template>
              </template>
              <div class="perf-actions">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click="askAboutCreative(detail.material.creative_title || String(detail.material.creative_id))"
                >
                  带上下文去问数
                </el-button>
                <el-button size="small" :loading="binding" @click="bindCreative(null)">解除关联</el-button>
              </div>
            </template>

            <template v-else>
              <div class="bind-box">
                <el-input
                  v-model="creativeKeyword"
                  clearable
                  placeholder="输入创意标题关键词，检索投放创意"
                  :loading="creativeSearching"
                  @input="onCreativeKeywordInput"
                >
                  <template #prefix><el-icon><Search /></el-icon></template>
                </el-input>
                <div v-if="creativeCandidates.length" class="bind-candidates">
                  <button
                    v-for="option in creativeCandidates"
                    :key="option.creative_id"
                    type="button"
                    class="bind-candidate"
                    @click="bindCreative(option.creative_id)"
                  >
                    <span class="bind-title">{{ option.title }}</span>
                    <span class="bind-meta muted">
                      #{{ option.creative_id }} · {{ option.video_type || '未知类型' }}
                      <template v-if="option.duration_sec"> · {{ option.duration_sec }}s</template>
                      <template v-if="option.in_flight"> · 近期有消耗</template>
                    </span>
                  </button>
                </div>
                <p v-else-if="creativeKeyword && !creativeSearching" class="md-muted">
                  没有匹配的创意，换个关键词试试（检索 ad_creative 标题）。
                </p>
              </div>
            </template>
          </section>

          <section v-if="detail.analysis.kind === 'video'" class="md-section md-gate">
            <h3 class="md-section-title">
              上传准入判定
              <span class="md-section-hint">按平台规格 + 广告法/内容合规综合判定</span>
              <el-button
                class="md-title-action"
                size="small"
                :icon="MagicStick"
                :loading="aiReviewing"
                :disabled="!canAiReview"
                @click="runAiReview"
              >
                {{ aiReviewing ? 'AI 合规检测中…' : aiCompliance ? '重新 AI 合规检测' : 'AI 视觉合规检测' }}
              </el-button>
            </h3>
            <div v-if="uploadCheck && platformChecks.length" class="md-gate-body">
              <div class="md-platform-tabs" role="tablist">
                <button
                  v-for="p in platformChecks"
                  :key="p.id"
                  type="button"
                  class="md-platform-tab"
                  :class="[uploadStatusClass(p.status), { active: p.id === (currentPlatformCheck?.id || selectedPlatform) }]"
                  @click="selectedPlatform = p.id"
                >
                  <span class="md-platform-dot"></span>
                  <span class="md-platform-name">{{ p.label.split('（')[0].split(' / ')[0] }}</span>
                  <em>
                    {{ p.blockers.length ? `${p.blockers.length} 阻断` : p.warnings.length ? `${p.warnings.length} 建议` : '通过' }}
                  </em>
                </button>
              </div>

              <template v-if="currentPlatformCheck">
                <div class="md-verdict" :class="uploadStatusClass(currentPlatformCheck.status)">
                  <div class="md-verdict-icon">
                    <el-icon v-if="currentPlatformCheck.status === 'pass'"><CircleCheck /></el-icon>
                    <el-icon v-else-if="currentPlatformCheck.status === 'blocked'"><CircleClose /></el-icon>
                    <el-icon v-else><Warning /></el-icon>
                  </div>
                  <div class="md-verdict-main">
                    <div class="md-verdict-head">
                      <strong>{{ currentPlatformCheck.status_label }}</strong>
                      <span class="md-verdict-tag">{{ currentPlatformCheck.can_upload ? '可上传' : '暂不能上传' }}</span>
                      <span class="md-verdict-platform">{{ currentPlatformCheck.label }}</span>
                    </div>
                    <p class="md-verdict-summary">{{ currentPlatformCheck.summary }}</p>
                    <p class="md-verdict-req">平台要求：{{ platformRequirement(currentPlatformCheck) }}</p>
                  </div>
                </div>

                <div class="md-gate-actions">
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="MagicStick"
                    :loading="aiFixing && fixingKey === 'global'"
                    :disabled="!canAiFix || fixableCount === 0"
                    @click="runAiFix({ key: 'global' })"
                  >
                    {{
                      aiFixing && fixingKey === 'global'
                        ? 'AI 自动修复中…'
                        : fixableCount > 0
                          ? `AI 自动修复可修复项（${fixableCount}）`
                          : '暂无可自动修复项'
                    }}
                  </el-button>
                  <span class="md-gate-tip">
                    {{
                      fixableCount > 0
                        ? 'AI 会改写分镜文案并按平台修正画幅/帧率/时长，写回下方分镜草稿，不改动原始文件'
                        : '当前平台没有可自动修复的阻断/建议项；人工项请按建议处理后重新分析'
                    }}
                  </span>
                </div>

                <div v-if="aiFixError" class="md-render-error md-ai-fix-error">{{ aiFixError }}</div>
                <div v-if="aiFixSummary" class="md-ai-fix-result">
                  <div class="md-ai-fix-head">
                    <el-icon><CircleCheck /></el-icon>
                    <strong>{{ aiFixSummary }}</strong>
                  </div>
                  <ul v-if="aiFixChanges.length" class="md-ai-change-list">
                    <li v-for="(change, index) in aiFixChanges" :key="index">{{ change }}</li>
                  </ul>
                  <ul v-if="aiFixNotes.length" class="md-ai-note-list">
                    <li v-for="(note, index) in aiFixNotes" :key="index">{{ note }}</li>
                  </ul>
                  <div class="md-ai-fix-actions">
                    <el-button size="small" type="primary" link @click="scrollToDraft">
                      查看分镜草稿并重新渲染
                    </el-button>
                  </div>
                </div>

                <div v-if="currentPlatformCheck.blockers.length" class="md-gate-list-block">
                  <p class="md-gate-subtitle danger">
                    阻断项（{{ currentPlatformCheck.blockers.length }}）· 不解决无法通过上传判定
                  </p>
                  <div class="md-gate-list">
                    <div
                      v-for="(item, index) in currentPlatformCheck.blockers"
                      :key="`b-${index}-${item.code}`"
                      class="md-gate-item blocker"
                    >
                      <div class="md-gate-item-main">
                        <div class="md-gate-item-head">
                          <span class="md-gate-cat">{{ item.category_label }}</span>
                          <strong>{{ item.title }}</strong>
                        </div>
                        <p class="md-gate-detail">{{ item.detail }}</p>
                        <p class="md-gate-advice">建议：{{ item.advice }}</p>
                      </div>
                      <div class="md-gate-item-action">
                        <el-tag v-if="item.fixed_in_draft" size="small" type="success" effect="plain" round>
                          已在草稿修改 · 待重新渲染
                        </el-tag>
                        <el-tag v-else-if="item.fix_type === 'manual'" size="small" effect="plain" round>
                          需人工处理
                        </el-tag>
                        <el-button
                          v-else
                          size="small"
                          :type="item.fix_type === 'ai_review' ? 'default' : 'primary'"
                          plain
                          :icon="item.fix_type === 'ai_review' ? MagicStick : undefined"
                          :loading="
                            (fixingKey === uploadItemKey('blockers', index, item) && aiFixing) ||
                            (item.fix_type === 'ai_review' && aiReviewing)
                          "
                          :disabled="item.fix_type === 'ai_review' ? !canAiReview : !canAiFix"
                          @click="triggerItemAction(item, 'blockers', index)"
                        >
                          {{ fixActionLabel(item, uploadItemKey('blockers', index, item)) }}
                        </el-button>
                      </div>
                    </div>
                  </div>
                </div>

                <div v-if="currentPlatformCheck.warnings.length" class="md-gate-list-block">
                  <p class="md-gate-subtitle warn">
                    建议优化（{{ currentPlatformCheck.warnings.length }}）· 不影响能否上传，但会影响投放效果
                  </p>
                  <div class="md-gate-list compact">
                    <div
                      v-for="(item, index) in currentPlatformCheck.warnings"
                      :key="`w-${index}-${item.code}`"
                      class="md-gate-item warning"
                    >
                      <div class="md-gate-item-main">
                        <div class="md-gate-item-head">
                          <span class="md-gate-cat">{{ item.category_label }}</span>
                          <strong>{{ item.title }}</strong>
                        </div>
                        <p class="md-gate-detail">{{ item.detail }}</p>
                        <p class="md-gate-advice">建议：{{ item.advice }}</p>
                      </div>
                      <div v-if="item.fix_type !== 'manual'" class="md-gate-item-action">
                        <el-tag v-if="item.fixed_in_draft" size="small" type="success" effect="plain" round>
                          已在草稿修改 · 待重新渲染
                        </el-tag>
                        <el-button
                          v-else
                          size="small"
                          :type="item.fix_type === 'ai_review' ? 'default' : 'primary'"
                          plain
                          :icon="item.fix_type === 'ai_review' ? MagicStick : undefined"
                          :loading="
                            (fixingKey === uploadItemKey('warnings', index, item) && aiFixing) ||
                            (item.fix_type === 'ai_review' && aiReviewing)
                          "
                          :disabled="item.fix_type === 'ai_review' ? !canAiReview : !canAiFix"
                          @click="triggerItemAction(item, 'warnings', index)"
                        >
                          {{ fixActionLabel(item, uploadItemKey('warnings', index, item)) }}
                        </el-button>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="md-compliance-scan">
                  <div class="md-compliance-line">
                    <span class="md-compliance-label">脚本合规扫描</span>
                    <span>{{ currentPlatformCheck.content_scan.message }}</span>
                  </div>
                  <div class="md-compliance-line">
                    <span class="md-compliance-label">AI 画面合规</span>
                    <span v-if="aiCompliance">
                      {{ aiCompliance.risk_label }} · {{ aiCompliance.compliance_score }} 分 · 抽检
                      {{ aiCompliance.frame_count }} 帧 · {{ formatTime(aiCompliance.reviewed_at) }}
                      <template v-if="aiCompliance.pending_rerender">
                        · 已在分镜草稿修改，重新渲染后复检生效
                      </template>
                    </span>
                    <span v-else>
                      尚未检测，点击右上角「AI 视觉合规检测」识别画面内嵌文字、二维码、联系方式等
                    </span>
                  </div>
                </div>

                <div v-if="aiCompliance" class="md-ai-review">
                  <div class="md-ai-review-head">
                    <div>
                      <strong>AI 画面合规审查结果</strong>
                      <span class="md-section-hint">
                        {{ aiCompliance.model || '视觉模型' }} · 抽检 {{ aiCompliance.frame_count }} 帧
                      </span>
                    </div>
                    <span class="md-ai-risk" :class="aiCompliance.risk_level">
                      {{ aiCompliance.risk_label }} · {{ aiCompliance.compliance_score }} 分
                    </span>
                  </div>
                  <p class="md-ai-review-summary">{{ aiCompliance.summary }}</p>
                  <div v-if="aiCompliance.issues.length" class="md-ai-issue-list">
                    <div
                      v-for="issue in aiCompliance.issues"
                      :key="issue.id"
                      class="md-ai-issue"
                      :class="issue.severity"
                    >
                      <div class="md-ai-issue-main">
                        <div class="md-ai-issue-head">
                          <span class="md-ai-issue-sev">
                            {{ issue.severity === 'error' ? '高风险' : issue.severity === 'warn' ? '中风险' : '提示' }}
                          </span>
                          <span class="md-ai-issue-cat">{{ issue.category_label }}</span>
                          <strong>{{ issue.title }}</strong>
                          <span v-if="issue.fixed_in_draft" class="md-ai-fixed-tag">已在草稿修改 · 待重新渲染</span>
                        </div>
                        <p class="md-gate-detail">{{ issue.evidence }}</p>
                        <p class="md-gate-advice">建议：{{ issue.advice }}</p>
                      </div>
                      <div class="md-gate-item-action">
                        <el-tag v-if="!issue.fixable" size="small" effect="plain" round>需人工修改原片</el-tag>
                        <el-button v-else-if="issue.fixed_in_draft" size="small" disabled>已修改</el-button>
                        <el-button
                          v-else
                          size="small"
                          type="primary"
                          plain
                          :loading="aiFixing && fixingKey === `aiissue:${issue.id}`"
                          :disabled="!canAiFix"
                          @click="
                            runAiFix({
                              key: `aiissue:${issue.id}`,
                              issueIds: [issue.id],
                              instruction: `${issue.title}：${issue.evidence}；${issue.advice}`,
                            })
                          "
                        >
                          {{ aiFixing && fixingKey === `aiissue:${issue.id}` ? '修改中…' : 'AI 修改' }}
                        </el-button>
                      </div>
                    </div>
                  </div>
                  <p v-else class="md-muted">关键帧未发现需要修改的合规问题。</p>
                  <div v-if="aiCompliance.visible_text?.length" class="md-ai-visible">
                    <span class="md-compliance-label">识别到的画面文字</span>
                    <span>{{ aiCompliance.visible_text.join(' / ') }}</span>
                  </div>
                </div>
              </template>
            </div>
            <p v-else class="md-muted">当前分析缓存尚未包含上传准入判定，请点击上方「重新分析」生成。</p>
          </section>

          <section class="md-section">
            <h3 class="md-section-title">体检评分</h3>
            <div class="md-dims">
              <div v-for="dim in detail.analysis.dimensions" :key="dim.key" class="md-dim">
                <div class="md-dim-head">
                  <span>{{ dim.label }}</span>
                  <strong :class="scoreLevel(dim.score)">{{ dim.score }}</strong>
                </div>
                <div class="md-dim-bar">
                  <i :class="scoreLevel(dim.score)" :style="{ width: `${dim.score}%` }"></i>
                </div>
                <p class="md-dim-detail">{{ dim.detail }}</p>
              </div>
            </div>
          </section>

          <section
            v-if="detail.analysis.issues.length || detail.analysis.suggestions.length"
            class="md-section"
          >
            <h3 class="md-section-title">
              问题与优化建议
              <el-button
                v-if="detail.analysis.kind === 'video' && detail.analysis.upload_check"
                class="md-title-action"
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :loading="aiFixing && fixingKey === 'global'"
                :disabled="!canAiFix"
                @click="runAiFix({ key: 'global' })"
              >
                {{ aiFixing && fixingKey === 'global' ? 'AI 修复中…' : 'AI 修复问题' }}
              </el-button>
            </h3>
            <div v-if="issueGroups.length" class="md-issue-groups">
              <div v-for="group in issueGroups" :key="group.key" class="md-issue-group">
                <p class="md-issue-group-label" :class="group.key">{{ group.label }}（{{ group.list.length }}）</p>
                <div class="md-issue-list">
                  <div
                    v-for="(issue, index) in group.list"
                    :key="`${group.key}-${index}`"
                    class="md-issue"
                    :class="issue.level"
                  >
                    <span class="md-issue-dot"></span>
                    <span>{{ issue.text }}</span>
                  </div>
                </div>
              </div>
            </div>
            <p v-else class="md-muted">体检未发现明显问题。</p>
            <ul v-if="detail.analysis.suggestions.length" class="md-suggestions">
              <li v-for="(tip, index) in detail.analysis.suggestions" :key="index">{{ tip }}</li>
            </ul>
          </section>

          <section v-if="detail.analysis.visual.keyframes.length" class="md-section">
            <h3 class="md-section-title">
              关键帧
              <span class="md-section-hint">{{ detail.analysis.visual.keyframes.length }} 帧 · 均匀抽帧</span>
            </h3>
            <div class="md-frames">
              <div
                v-for="frame in detail.analysis.visual.keyframes"
                :key="frame.index"
                class="md-frame"
                :title="`${frame.t.toFixed(1)}s · 亮度 ${frame.brightness} · 对比度 ${frame.contrast}`"
              >
                <img v-if="frameUrl(frame.url)" :src="frameUrl(frame.url)" alt="">
                <span class="md-frame-time">{{ frame.t.toFixed(1) }}s</span>
              </div>
            </div>
          </section>

          <section v-if="detail.analysis.kind === 'video'" class="md-section">
            <h3 class="md-section-title">
              镜头切分
              <span class="md-section-hint">
                {{ detail.analysis.shots.count }} 个镜头 · 平均
                {{ detail.analysis.shots.avg_duration.toFixed(2) }}s/镜
              </span>
            </h3>
            <p v-if="detail.analysis.shots.error" class="md-muted">
              {{ detail.analysis.shots.error }}
            </p>
            <div v-if="detail.analysis.shots.scenes.length" class="md-scenes">
              <div
                v-for="scene in detail.analysis.shots.scenes"
                :key="scene.index"
                class="md-scene"
              >
                <div class="md-scene-thumb">
                  <img v-if="frameUrl(scene.frame_url)" :src="frameUrl(scene.frame_url)" alt="">
                  <span class="md-scene-index">#{{ scene.index }}</span>
                </div>
                <p class="md-scene-meta">{{ scene.start.toFixed(1) }}s – {{ scene.end.toFixed(1) }}s</p>
                <p class="md-scene-dur">{{ scene.duration.toFixed(1) }}s</p>
              </div>
            </div>
          </section>

          <section class="md-section">
            <h3 class="md-section-title">规格参数</h3>
            <div class="md-metrics">
              <div v-for="row in metrics" :key="row.label" class="md-metric">
                <span class="md-metric-label">{{ row.label }}</span>
                <span class="md-metric-value">{{ row.value }}</span>
              </div>
            </div>
          </section>

          <section v-if="detail.analysis.validation.checks.length" class="md-section">
            <h3 class="md-section-title">
              校验明细
              <span class="md-section-hint">
                {{ detail.analysis.validation.ok ? '全部通过' : '存在异常项' }}
              </span>
            </h3>
            <div class="md-checks">
              <div
                v-for="check in detail.analysis.validation.checks"
                :key="check.name"
                class="md-check"
                :class="check.ok ? 'ok' : check.level === 'error' ? 'error' : 'warn'"
              >
                <span class="md-check-mark">{{ check.ok ? '✓' : check.level === 'error' ? '✕' : '!' }}</span>
                <span class="md-check-name">{{ check.name }}</span>
                <span class="md-check-detail">{{ check.detail }}</span>
              </div>
            </div>
          </section>

          <section id="md-draft-section" class="md-section">
            <h3 class="md-section-title">
              分镜还原
              <span class="md-section-hint">
                {{
                  detail.analysis.storyboard_renderable
                    ? '校验通过，可直接渲染或保存到分镜库'
                    : '分镜草稿存在待修正项'
                }}
              </span>
            </h3>
            <div v-if="detail.analysis.storyboard_errors.length" class="md-draft-errors">
              <p v-for="(err, index) in detail.analysis.storyboard_errors" :key="index">· {{ err }}</p>
            </div>
            <p class="md-muted md-draft-tip">
              直接在下方按镜头编辑（标题 / 字幕 / 时长，可增删排序），改完即可保存或渲染出片；镜头画面已落盘到
              config/video_render/assets/materials/。渲染成片优先还原渲染源分镜，其他素材按镜头切点还原。
            </p>

            <div v-if="draftScenes.length" class="md-scene-form">
              <div v-for="(scene, index) in draftScenes" :key="scene.id" class="md-scene-row">
                <div class="md-scene-form-thumb">
                  <img v-if="scene.frameUrl && frameUrl(scene.frameUrl)" :src="frameUrl(scene.frameUrl)" alt="">
                  <span v-else-if="scene.color" class="md-scene-color" :style="{ background: scene.color }"></span>
                  <span v-else class="md-muted">#</span>
                  <em>#{{ index + 1 }}</em>
                </div>
                <div class="md-scene-form-fields">
                  <el-input
                    :model-value="scene.title"
                    size="small"
                    placeholder="镜头标题（如：前 3 秒钩子）"
                    @update:model-value="patchScene(index, { title: String($event) })"
                  />
                  <el-input
                    :model-value="scene.subtitle"
                    size="small"
                    placeholder="字幕（可空）"
                    @update:model-value="patchScene(index, { subtitle: String($event) })"
                  />
                  <el-input-number
                    :model-value="scene.duration"
                    size="small"
                    :min="0.3"
                    :max="30"
                    :step="0.5"
                    :controls="false"
                    @update:model-value="patchScene(index, { duration: Number($event) || 1 })"
                  />
                </div>
                <div class="md-scene-form-actions">
                  <button type="button" :disabled="index === 0" @click="moveScene(index, -1)">↑</button>
                  <button
                    type="button"
                    :disabled="index === draftScenes.length - 1"
                    @click="moveScene(index, 1)"
                  >
                    ↓
                  </button>
                  <button type="button" class="danger" @click="removeScene(index)">删</button>
                </div>
              </div>
            </div>
            <p v-else-if="draftText" class="md-muted">
              当前草稿无法按镜头解析（可能是还原的渲染源分镜），请使用下方 JSON 高级视图编辑。
            </p>

            <button type="button" class="md-json-toggle" @click="showDraftJson = !showDraftJson">
              {{ showDraftJson ? '收起' : '展开' }} JSON 高级视图
            </button>
            <el-input
              v-if="showDraftJson"
              v-model="draftText"
              type="textarea"
              :rows="12"
              class="md-json-input"
              spellcheck="false"
              placeholder="分镜 JSON"
              @change="syncDraftScenes"
            />
            <div class="md-draft-actions">
              <el-button size="small" @click="resetDraft">恢复默认</el-button>
              <el-button size="small" :icon="DocumentCopy" @click="copyDraft">复制 JSON</el-button>
              <el-button size="small" :loading="saving" @click="saveDraft">保存为分镜</el-button>
              <el-button
                size="small"
                type="primary"
                :icon="VideoPlay"
                :loading="rendering"
                @click="renderDraft"
              >
                用此分镜渲染
              </el-button>
            </div>
            <p v-if="savedStoryboardName" class="md-saved-hint">
              已保存为「{{ savedStoryboardName }}」，可在「视频渲染」中批量出片，或
              <el-button link type="primary" size="small" class="md-studio-link" @click="openInStudio">
                去视频工坊编辑 / 预检
              </el-button>
            </p>
            <div v-if="renderError" class="md-render-error">{{ renderError }}</div>
            <div v-if="renderResult" class="md-render-result">
              <div class="md-render-head">
                <strong>{{ renderResult.ok ? '渲染成功' : '渲染完成但校验未通过' }}</strong>
                <span class="md-section-hint">
                  任务 {{ renderResult.job_id }} · 成功 {{ renderResult.summary.ok }}/{{
                    renderResult.summary.total
                  }}
                </span>
              </div>
              <p v-if="renderResult.items[0]?.error" class="md-render-error">
                {{ renderResult.items[0].error }}
              </p>
              <div class="md-render-actions">
                <el-button
                  v-if="renderResult.items[0]?.download_url"
                  size="small"
                  type="primary"
                  :icon="Download"
                  @click="
                    downloadAsset(
                      renderResult.items[0].download_url,
                      renderResult.items[0].file,
                    )
                  "
                >
                  下载成片
                </el-button>
                <el-button
                  v-if="renderedMaterial"
                  size="small"
                  :icon="View"
                  @click="openDetail(renderedMaterial)"
                >
                  查看新成片
                </el-button>
                <el-button size="small" @click="reloadList">刷新素材库</el-button>
              </div>
            </div>
          </section>

          <footer class="md-drawer-foot">
            <span class="md-muted">素材 ID：{{ detail.material.id }}</span>
            <el-button
              v-if="!detail.material.readonly"
              size="small"
              type="danger"
              plain
              :icon="Delete"
              @click="removeFromDrawer"
            >
              删除素材
            </el-button>
          </footer>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.material-file-input {
  display: none;
}

.material-upload-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px 14px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.material-stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}

.material-stat {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  padding: 14px 16px;
  background: var(--panel);
  border: 1px solid var(--border-muted);
  border-radius: 14px;
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.material-stat-label {
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
}

.material-stat-value {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}

.material-stat-sub {
  color: var(--muted);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.material-toolbar {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px 20px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.material-toolbar-main {
  flex: 1 1 620px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.material-toolbar .material-search {
  width: 100%;
  max-width: none;
}

.material-filters {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}

.material-filters .list-filter {
  width: 100%;
  min-width: 0;
}

.material-toolbar-tail {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px 12px;
  min-height: 32px;
  padding-top: 1px;
}

.material-toolbar .toolbar-end {
  margin-left: 0;
}

.material-toolbar-tail :deep(.el-button + .el-button),
.batch-bar-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  margin: 0 0 16px;
  padding: 10px 14px;
  border: 1px solid color-mix(in srgb, var(--brand) 30%, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--brand) 6%, var(--panel));
}

.batch-bar-info {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 14px;
  min-width: 0;
  font-size: 13px;
  color: var(--text);
}

.batch-count {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.batch-count strong {
  color: var(--brand);
  font-size: 13px;
}

.batch-bar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.material-hint {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  white-space: nowrap;
}

.material-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
  gap: 14px;
}

.material-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  cursor: pointer;
  transition:
    transform 0.18s ease,
    box-shadow 0.18s ease,
    border-color 0.18s ease;
}

.material-card:hover {
  border-color: var(--brand);
  box-shadow: var(--lift-shadow);
  transform: translateY(-2px);
}

.material-card.active {
  border-color: var(--brand);
  box-shadow: 0 0 0 1px var(--brand);
}

.material-card.batch-mode {
  user-select: none;
}

.material-card.selected {
  border-color: var(--brand);
  background: color-mix(in srgb, var(--brand) 5%, var(--panel));
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--brand) 55%, transparent);
}

.material-card.selected:hover {
  box-shadow: 0 0 0 2px var(--brand), var(--lift-shadow);
}

.material-select-mark {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 1.5px solid rgba(255, 255, 255, 0.9);
  border-radius: 50%;
  background: rgba(15, 23, 42, 0.42);
  color: #fff;
  font-size: 16px;
  cursor: pointer;
  backdrop-filter: blur(4px);
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    transform 0.16s ease;
}

.material-select-mark:hover {
  transform: scale(1.06);
}

.material-select-mark.checked {
  background: var(--brand);
  border-color: var(--brand);
}

.material-card.batch-mode .material-chip.duration {
  right: 42px;
}

.material-thumb {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 168px;
  overflow: hidden;
  background: linear-gradient(135deg, var(--app-bg), var(--hover-bg));
  border-bottom: 1px solid var(--border-muted);
}

.material-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.material-thumb-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.material-chip {
  position: absolute;
  top: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.62);
  color: #fff;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.5;
  backdrop-filter: blur(6px);
}

.material-chip.kind {
  left: 8px;
}

.material-chip.source {
  left: 58px;
  background: rgba(9, 105, 218, 0.85);
}

.material-chip.duration {
  right: 8px;
  font-variant-numeric: tabular-nums;
}

.material-body {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 6px;
  padding: 12px 14px;
}

.material-name-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.material-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 650;
  line-height: 1.45;
}

.material-score {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  flex-shrink: 0;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  line-height: 1.5;
}

.material-score small {
  font-size: 10px;
  font-weight: 600;
}

.material-score.excellent {
  background: rgba(26, 127, 55, 0.14);
  color: var(--success);
}

.material-score.good {
  background: var(--brand-soft);
  color: var(--brand);
}

.material-score.fair {
  background: rgba(154, 103, 0, 0.14);
  color: var(--warning);
}

.material-score.weak {
  background: var(--danger-bg);
  color: var(--danger);
}

.material-score.pending {
  background: var(--hover-bg);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
}

.material-meta {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.material-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px solid var(--border-muted);
}

.material-time {
  color: var(--muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.material-card-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px;
}

.material-card-actions .row-action {
  font-size: 12px;
}

@media (max-width: 960px) {
  .material-stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .material-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .material-toolbar {
    padding: 12px;
    gap: 10px;
  }

  .material-toolbar-main {
    flex-basis: 100%;
    order: 2;
  }

  .material-toolbar-tail {
    order: 1;
    width: 100%;
    justify-content: space-between;
    padding-top: 0;
  }

  .material-filters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .material-hint {
    flex: 1 1 100%;
    margin-left: 0;
    white-space: normal;
  }

  .batch-bar {
    align-items: flex-start;
    padding: 10px 12px;
  }

  .batch-bar-actions {
    width: 100%;
  }

  .batch-bar-actions :deep(.el-button) {
    flex: 1 1 calc(50% - 4px);
    margin-left: 0;
  }

  .page-actions {
    flex-wrap: wrap;
  }
}
</style>

<style>
/* 抽屉挂载在 body 下，用独立类名前缀补充容器尺寸与内容间距 */
.material-drawer .el-drawer__body {
  padding: 0;
  overflow: hidden;
}

.material-drawer .md-drawer-body {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow-y: auto;
  padding: 20px 22px 28px;
  background: var(--panel);
  color: var(--text);
}

.material-drawer .md-drawer-head {
  position: sticky;
  top: 0;
  z-index: 2;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin: -20px -22px 14px;
  padding: 18px 22px 12px;
  background: var(--panel);
  border-bottom: 1px solid var(--border-muted);
}

.material-drawer .md-drawer-title {
  min-width: 0;
}

.material-drawer .md-drawer-title h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.material-drawer .md-drawer-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.material-drawer .md-state {
  padding: 40px 0;
}

.material-drawer .md-section {
  padding: 16px 0;
  border-bottom: 1px solid var(--border-muted);
}

.material-drawer .md-section:last-of-type {
  border-bottom: 0;
}

.material-drawer .md-section-title {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  margin: 0 0 12px;
  font-size: 14px;
  font-weight: 700;
}

.material-drawer .md-section-hint {
  color: var(--muted);
  font-size: 12px;
  font-weight: 400;
}

.material-drawer .md-muted {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.material-drawer .md-overview {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.material-drawer .md-preview {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 200px;
  max-height: 360px;
  overflow: hidden;
  background: #0b0f14;
  border-radius: 14px;
}

.material-drawer .md-preview video,
.material-drawer .md-preview img {
  display: block;
  max-width: 100%;
  max-height: 360px;
}

.material-drawer .md-preview.image img {
  object-fit: contain;
}

.material-drawer .md-preview-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: rgba(255, 255, 255, 0.66);
  font-size: 12px;
  padding: 48px 0;
}

.material-drawer .md-score-card {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 14px 16px;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
  border-radius: 14px;
}

.material-drawer .md-score-ring {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 78px;
  height: 78px;
  border-radius: 50%;
  background: conic-gradient(var(--ring-color) var(--ring-pct), var(--border-muted) 0);
}

.material-drawer .md-score-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 62px;
  height: 62px;
  border-radius: 50%;
  background: var(--panel);
  line-height: 1.15;
}

.material-drawer .md-score-inner strong {
  font-size: 22px;
  font-weight: 750;
  font-variant-numeric: tabular-nums;
}

.material-drawer .md-score-inner span {
  color: var(--muted);
  font-size: 10px;
  font-weight: 600;
}

.material-drawer .md-score-side {
  min-width: 0;
  flex: 1;
}

.material-drawer .md-score-headline {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  line-height: 1.45;
}

.material-drawer .md-score-sub {
  margin: 4px 0 10px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.material-drawer .md-overview-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.material-drawer .md-dims {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px 18px;
}

.material-drawer .md-dim-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
}

.material-drawer .md-dim-head strong {
  font-size: 14px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.material-drawer .md-dim-head strong.excellent,
.material-drawer .md-check.ok .md-check-mark {
  color: var(--success);
}

.material-drawer .md-dim-head strong.good {
  color: var(--brand);
}

.material-drawer .md-dim-head strong.fair {
  color: var(--warning);
}

.material-drawer .md-dim-head strong.weak {
  color: var(--danger);
}

.material-drawer .md-dim-bar {
  height: 6px;
  margin: 6px 0 5px;
  overflow: hidden;
  background: var(--border-muted);
  border-radius: 999px;
}

.material-drawer .md-dim-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--brand);
  transition: width 0.35s ease;
}

.material-drawer .md-dim-bar i.excellent {
  background: var(--success);
}

.material-drawer .md-dim-bar i.fair {
  background: var(--warning);
}

.material-drawer .md-dim-bar i.weak {
  background: var(--danger);
}

.material-drawer .md-dim-detail {
  margin: 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.material-drawer .md-issue-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.material-drawer .md-issue {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--app-bg);
  font-size: 12px;
  line-height: 1.55;
}

.material-drawer .md-issue-dot {
  flex-shrink: 0;
  width: 7px;
  height: 7px;
  margin-top: 5px;
  border-radius: 50%;
  background: var(--muted);
}

.material-drawer .md-issue.error {
  background: var(--danger-bg);
  color: var(--danger);
}

.material-drawer .md-issue.error .md-issue-dot {
  background: var(--danger);
}

.material-drawer .md-issue.warn {
  background: var(--warning-bg);
  color: var(--warning);
}

.material-drawer .md-issue.warn .md-issue-dot {
  background: var(--warning);
}

.material-drawer .md-issue.info .md-issue-dot {
  background: var(--brand);
}

.material-drawer .md-suggestions {
  margin: 10px 0 0;
  padding-left: 18px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.7;
}

.material-drawer .md-frames {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(108px, 1fr));
  gap: 10px;
}

.material-drawer .md-frame {
  position: relative;
  height: 136px;
  overflow: hidden;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
  border-radius: 10px;
}

.material-drawer .md-frame img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.material-drawer .md-frame-time {
  position: absolute;
  left: 6px;
  bottom: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.66);
  color: #fff;
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  line-height: 1.5;
}

.material-drawer .md-scenes {
  display: flex;
  gap: 10px;
  overflow-x: auto;
  padding-bottom: 4px;
}

.material-drawer .md-scene {
  flex: 0 0 108px;
  min-width: 0;
}

.material-drawer .md-scene-thumb {
  position: relative;
  height: 140px;
  overflow: hidden;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
  border-radius: 10px;
}

.material-drawer .md-scene-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.material-drawer .md-scene-index {
  position: absolute;
  top: 6px;
  left: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.66);
  color: #fff;
  font-size: 10px;
  line-height: 1.5;
}

.material-drawer .md-scene-meta {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.material-drawer .md-scene-dur {
  margin: 1px 0 0;
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.material-drawer .md-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 10px;
}

.material-drawer .md-metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  padding: 9px 11px;
  background: var(--app-bg);
  border-radius: 10px;
}

.material-drawer .md-metric-label {
  color: var(--muted);
  font-size: 11px;
}

.material-drawer .md-metric-value {
  font-size: 12px;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}

.material-drawer .md-checks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.material-drawer .md-check {
  display: grid;
  grid-template-columns: 18px 78px minmax(0, 1fr);
  gap: 8px;
  align-items: start;
  padding: 6px 8px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.5;
}

.material-drawer .md-check:hover {
  background: var(--hover-bg);
}

.material-drawer .md-check-mark {
  font-weight: 700;
  text-align: center;
}

.material-drawer .md-check.error .md-check-mark {
  color: var(--danger);
}

.material-drawer .md-check.warn .md-check-mark {
  color: var(--warning);
}

.material-drawer .md-check-name {
  font-weight: 600;
  white-space: nowrap;
}

.material-drawer .md-check-detail {
  color: var(--muted);
  overflow-wrap: anywhere;
}

.material-drawer .md-draft-tip {
  margin-bottom: 10px;
}

.material-drawer .md-draft-errors {
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--danger-bg);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.6;
}

.material-drawer .md-draft-errors p {
  margin: 0;
}

.material-drawer .md-json-input textarea {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace;
  font-size: 12px;
  line-height: 1.55;
  tab-size: 2;
}

.material-drawer .md-draft-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.material-drawer .md-draft-actions .el-button + .el-button {
  margin-left: 0;
}

.material-drawer .md-studio-link {
  height: auto;
  padding: 0;
  margin-left: 2px;
  font-size: inherit;
  vertical-align: baseline;
}

.md-saved-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--success);
}

.material-drawer .md-render-error {
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--danger-bg);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.material-drawer .md-render-result {
  margin-top: 12px;
  padding: 12px 14px;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
  border-radius: 12px;
}

.material-drawer .md-render-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  font-size: 13px;
}

.material-drawer .md-render-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.material-drawer .md-render-actions .el-button + .el-button {
  margin-left: 0;
}

.material-drawer .md-drawer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 14px;
  margin-top: 4px;
  border-top: 1px solid var(--border-muted);
}

/* 上传准入判定 & AI 合规审查 / 修复 */
.material-chip.upload {
  top: auto;
  left: 8px;
  bottom: 8px;
  background: rgba(180, 83, 9, 0.92);
}

.material-chip.upload.pass {
  background: rgba(22, 128, 61, 0.92);
}

.material-chip.upload.blocked {
  background: rgba(185, 28, 28, 0.92);
}

.material-drawer .md-title-action {
  margin-left: auto;
  flex-shrink: 0;
}

.material-drawer .md-gate-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.material-drawer .md-platform-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.material-drawer .md-platform-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-muted);
  background: var(--panel);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition:
    border-color 0.16s ease,
    background-color 0.16s ease,
    color 0.16s ease;
}

.material-drawer .md-platform-tab:hover {
  border-color: var(--brand);
  color: var(--text);
}

.material-drawer .md-platform-tab.active {
  border-color: var(--brand);
  background: var(--hover-bg);
  color: var(--text);
  font-weight: 600;
}

.material-drawer .md-platform-tab em {
  font-style: normal;
  font-size: 11px;
  font-weight: 500;
  opacity: 0.82;
}

.material-drawer .md-platform-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warning);
  flex-shrink: 0;
}

.material-drawer .md-platform-tab.pass .md-platform-dot {
  background: var(--success);
}

.material-drawer .md-platform-tab.blocked .md-platform-dot {
  background: var(--danger);
}

.material-drawer .md-verdict {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid rgba(180, 83, 9, 0.3);
  background: var(--warning-bg);
}

.material-drawer .md-verdict.pass {
  border-color: rgba(22, 128, 61, 0.32);
  background: rgba(22, 128, 61, 0.08);
}

.material-drawer .md-verdict.blocked {
  border-color: rgba(185, 28, 28, 0.32);
  background: var(--danger-bg);
}

.material-drawer .md-verdict-icon {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: var(--panel);
  color: var(--warning);
  font-size: 19px;
}

.material-drawer .md-verdict.pass .md-verdict-icon {
  color: var(--success);
}

.material-drawer .md-verdict.blocked .md-verdict-icon {
  color: var(--danger);
}

.material-drawer .md-verdict-main {
  flex: 1;
  min-width: 0;
}

.material-drawer .md-verdict-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 8px;
}

.material-drawer .md-verdict-head strong {
  font-size: 15px;
  font-weight: 700;
}

.material-drawer .md-verdict-tag {
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid currentColor;
  font-size: 11px;
  line-height: 1.5;
  color: var(--warning);
}

.material-drawer .md-verdict.pass .md-verdict-tag {
  color: var(--success);
}

.material-drawer .md-verdict.blocked .md-verdict-tag {
  color: var(--danger);
}

.material-drawer .md-verdict-platform {
  font-size: 11px;
  color: var(--muted);
}

.material-drawer .md-verdict-summary {
  margin: 4px 0 2px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
}

.material-drawer .md-verdict-req {
  margin: 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--muted);
}

.material-drawer .md-gate-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.material-drawer .md-gate-tip {
  flex: 1;
  min-width: 220px;
  font-size: 11px;
  line-height: 1.5;
  color: var(--muted);
}

.material-drawer .md-ai-fix-result {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--app-bg);
  border: 1px solid rgba(22, 128, 61, 0.32);
  font-size: 12px;
  line-height: 1.55;
}

.material-drawer .md-ai-fix-head {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  color: var(--success);
}

.material-drawer .md-ai-fix-head .el-icon {
  margin-top: 2px;
  flex-shrink: 0;
}

.material-drawer .md-ai-change-list,
.material-drawer .md-ai-note-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding-left: 18px;
}

.material-drawer .md-ai-change-list li {
  color: var(--text);
}

.material-drawer .md-ai-note-list li {
  color: var(--muted);
}

.material-drawer .md-ai-fix-actions {
  display: flex;
  justify-content: flex-end;
}

.material-drawer .md-ai-fix-error {
  margin-top: 0;
}

.material-drawer .md-gate-list-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.material-drawer .md-gate-subtitle {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
}

.material-drawer .md-gate-subtitle.danger {
  color: var(--danger);
}

.material-drawer .md-gate-subtitle.warn {
  color: var(--warning);
}

.material-drawer .md-gate-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.material-drawer .md-gate-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--border-muted);
  border-left-width: 3px;
  background: var(--panel);
}

.material-drawer .md-gate-item.blocker {
  border-left-color: var(--danger);
}

.material-drawer .md-gate-item.warning {
  border-left-color: var(--warning);
}

.material-drawer .md-gate-item-main,
.material-drawer .md-ai-issue-main {
  flex: 1;
  min-width: 0;
}

.material-drawer .md-gate-item-head,
.material-drawer .md-ai-issue-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 7px;
  font-size: 13px;
  line-height: 1.45;
}

.material-drawer .md-gate-cat {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border-muted);
  background: var(--app-bg);
  color: var(--muted);
  font-size: 10px;
  font-weight: 500;
}

.material-drawer .md-gate-detail {
  margin: 4px 0 2px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
  overflow-wrap: anywhere;
}

.material-drawer .md-gate-advice {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
  overflow-wrap: anywhere;
}

.material-drawer .md-gate-item-action {
  flex-shrink: 0;
}

.material-drawer .md-gate-item-action .el-button {
  margin-left: 0;
}

.material-drawer .md-compliance-scan {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--app-bg);
  border: 1px dashed var(--border-muted);
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
}

.material-drawer .md-compliance-line {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.material-drawer .md-compliance-label {
  flex-shrink: 0;
  width: 84px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.7;
}

.material-drawer .md-ai-review {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
}

.material-drawer .md-ai-review-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.material-drawer .md-ai-review-head > div {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 8px;
  font-size: 13px;
}

.material-drawer .md-ai-review-summary {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text);
}

.material-drawer .md-ai-risk {
  flex-shrink: 0;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border-muted);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--warning);
  background: var(--warning-bg);
}

.material-drawer .md-ai-risk.high {
  color: var(--danger);
  background: var(--danger-bg);
}

.material-drawer .md-ai-risk.low,
.material-drawer .md-ai-risk.none {
  color: var(--success);
  background: rgba(22, 128, 61, 0.1);
}

.material-drawer .md-ai-issue-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.material-drawer .md-ai-issue {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--border-muted);
  border-left-width: 3px;
  background: var(--panel);
}

.material-drawer .md-ai-issue.error {
  border-left-color: var(--danger);
}

.material-drawer .md-ai-issue.warn {
  border-left-color: var(--warning);
}

.material-drawer .md-ai-issue.info {
  border-left-color: var(--muted);
}

.material-drawer .md-ai-issue-head {
  font-size: 12px;
}

.material-drawer .md-ai-issue-sev {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 999px;
  color: #fff;
  background: var(--muted);
  font-size: 10px;
  font-weight: 600;
}

.material-drawer .md-ai-issue.error .md-ai-issue-sev {
  background: var(--danger);
}

.material-drawer .md-ai-issue.warn .md-ai-issue-sev {
  background: var(--warning);
}

.material-drawer .md-ai-issue-cat {
  font-size: 11px;
  color: var(--muted);
}

.material-drawer .md-ai-fixed-tag {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid currentColor;
  color: var(--success);
  font-size: 10px;
  line-height: 1.4;
}

.material-drawer .md-ai-visible {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
  overflow-wrap: anywhere;
}

@media (max-width: 768px) {
  .material-drawer .md-drawer-body {
    padding: 16px 14px 24px;
  }

  .material-drawer .md-gate-item,
  .material-drawer .md-ai-issue {
    flex-direction: column;
  }

  .material-drawer .md-gate-item-action {
    align-self: flex-end;
  }

  .material-drawer .md-title-action {
    margin-left: 0;
  }

  .material-drawer .md-drawer-head {
    margin: -16px -14px 12px;
    padding: 14px 14px 10px;
  }

  .material-drawer .md-score-card {
    flex-direction: column;
    align-items: flex-start;
  }

  .material-drawer .md-dims {
    grid-template-columns: minmax(0, 1fr);
  }

  .material-drawer .md-check {
    grid-template-columns: 18px 64px minmax(0, 1fr);
  }
}

/* ================= 效果总览 ================= */
.material-tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 0;
}

.material-tab {
  appearance: none;
  border: none;
  background: none;
  padding: 10px 16px 12px;
  font-size: 14px;
  font-weight: 600;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
}

.material-tab.active {
  color: var(--text);
  border-bottom-color: var(--brand);
}

.material-tab-hint {
  font-size: 12px;
  font-weight: 400;
  opacity: 0.75;
}

.overview-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.overview-range {
  font-size: 12px;
}

.overview-retry {
  text-align: center;
  margin-top: 8px;
}

.overview-grid {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
  gap: 14px;
  margin-bottom: 14px;
}

.overview-grid.two {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.overview-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--app-bg);
  padding: 14px 16px;
}

.overview-title {
  font-size: 14px;
  font-weight: 600;
  margin: 0 0 10px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.quadrant-legend {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-top: 10px;
}

.quadrant-item {
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12px;
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.quadrant-item strong {
  font-size: 13px;
}

.quadrant-item.good {
  border-color: color-mix(in srgb, var(--success) 45%, transparent);
}

.quadrant-item.warn {
  border-color: color-mix(in srgb, var(--warning) 45%, transparent);
}

.quadrant-item.bad {
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
}

.patterns-brief {
  font-size: 13px;
  line-height: 1.7;
  margin: 0 0 8px;
}

.patterns-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}

.patterns-facts span {
  font-size: 12px;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 2px 10px;
}

.rank-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 4px;
  border-bottom: 1px dashed var(--border);
  font-size: 13px;
}

.rank-row:last-child {
  border-bottom: none;
}

.rank-row.clickable {
  cursor: pointer;
}

.rank-row.clickable:hover {
  background: color-mix(in srgb, var(--brand) 6%, transparent);
}

.rank-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-weight: 500;
}

.rank-metrics {
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}

.rank-score {
  min-width: 34px;
  text-align: center;
  border-radius: 6px;
  padding: 2px 6px;
  font-weight: 700;
  font-size: 12px;
  border: 1px solid var(--border);
}

.rank-score.excellent { color: var(--success); }
.rank-score.good { color: var(--success); }
.rank-score.fair { color: var(--warning); }
.rank-score.weak { color: var(--danger); }
.rank-score.pending { color: var(--muted); font-weight: 400; }

.pending-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 14px;
}

.pending-row {
  appearance: none;
  border: 1px dashed var(--border);
  background: none;
  border-radius: 8px;
  padding: 7px 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  text-align: left;
  font-size: 13px;
}

.pending-row:hover {
  border-style: solid;
}

.overview-note {
  font-size: 12px;
  margin-top: 4px;
}

/* ================= 素材健康度 ================= */
.lifecycle-stages {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.lifecycle-stage {
  font-size: 12px;
  border-radius: 999px;
  padding: 3px 12px;
  border: 1px solid var(--border);
  color: var(--muted);
}

.lifecycle-stage b {
  font-size: 13px;
  margin-left: 2px;
}

.lifecycle-stage.good { color: var(--success); border-color: color-mix(in srgb, var(--success) 40%, transparent); }
.lifecycle-stage.warn { color: var(--warning); border-color: color-mix(in srgb, var(--warning) 40%, transparent); }
.lifecycle-stage.bad { color: var(--danger); border-color: color-mix(in srgb, var(--danger) 40%, transparent); }
.lifecycle-stage.info { color: var(--brand); border-color: color-mix(in srgb, var(--brand) 40%, transparent); }

.lifecycle-list {
  display: flex;
  flex-direction: column;
}

.lifecycle-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 4px;
  border-bottom: 1px dashed var(--border);
  font-size: 13px;
}

.lifecycle-row:last-child { border-bottom: none; }
.lifecycle-row.clickable { cursor: pointer; }
.lifecycle-row.clickable:hover { background: color-mix(in srgb, var(--brand) 6%, transparent); }
.lifecycle-row .rank-metrics b.good { color: var(--success); }
.lifecycle-row .rank-metrics b.warn { color: var(--warning); }
.lifecycle-row .rank-metrics b.bad { color: var(--danger); }
.lifecycle-row .el-button { flex-shrink: 0; }

.rank-score.sample {
  border: 1px dashed color-mix(in srgb, var(--warning) 55%, transparent);
  color: var(--warning);
}

/* ================= A/B 判定 ================= */
.ab-result {
  position: relative;
  padding-right: 30px;
}

.ab-close {
  position: absolute;
  top: 6px;
  right: 8px;
  appearance: none;
  border: none;
  background: none;
  font-size: 18px;
  line-height: 1;
  color: var(--muted);
  cursor: pointer;
  padding: 4px;
}

.ab-close:hover {
  color: var(--text);
}

.ab-bar {
  margin-bottom: 10px;
}

.ab-result {
  border: 1px solid var(--border);
  border-left: 3px solid var(--muted);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 12px;
}

.ab-result.significant {
  border-left-color: var(--danger);
}

.ab-conclusion {
  font-size: 13px;
  font-weight: 600;
  margin: 0 0 8px;
}

.ab-tests {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ab-test {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  flex-wrap: wrap;
}

.ab-test-label {
  font-weight: 600;
  min-width: 80px;
}

.ab-note {
  margin: 8px 0 0;
  font-size: 11px;
}

/* ================= 抽屉 · 内容质量（主口径） ================= */
.md-quality {
  border-left: 3px solid var(--warning, #d29922);
}

.quality-headline {
  display: flex;
  gap: 14px;
  align-items: flex-start;
  margin-bottom: 12px;
}

.quality-score-ring {
  width: 86px;
  height: 86px;
  border-radius: 50%;
  border: 3px solid var(--border);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  gap: 1px;
}

.quality-score-ring strong {
  font-size: 24px;
  font-variant-numeric: tabular-nums;
}

.quality-score-ring span {
  font-size: 11px;
  color: var(--muted);
}

.quality-score-ring.grade-A { border-color: var(--success); }
.quality-score-ring.grade-B { border-color: var(--brand); }
.quality-score-ring.grade-C { border-color: var(--warning); }
.quality-score-ring.grade-D { border-color: var(--danger); }

.quality-headline-main {
  flex: 1;
  min-width: 0;
}

.quality-summary {
  margin: 2px 0 8px;
  font-size: 13px;
  line-height: 1.6;
}

.quality-strengths {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.quality-chip {
  font-size: 12px;
  border: 1px solid color-mix(in srgb, var(--success) 40%, transparent);
  color: var(--success);
  border-radius: 999px;
  padding: 2px 10px;
}

.quality-dims {
  margin-bottom: 10px;
}

.quality-improvements-title {
  font-size: 12px;
  font-weight: 700;
  margin: 0 0 6px;
}

.quality-improvement {
  display: flex;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-bottom: 6px;
  align-items: flex-start;
}

.quality-priority {
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 700;
  border-radius: 6px;
  padding: 2px 7px;
  margin-top: 1px;
}

.quality-priority.high {
  color: var(--danger);
  border: 1px solid color-mix(in srgb, var(--danger) 45%, transparent);
}

.quality-priority.medium {
  color: var(--warning);
  border: 1px solid color-mix(in srgb, var(--warning) 45%, transparent);
}

.quality-priority.low {
  color: var(--muted);
  border: 1px solid var(--border);
}

.quality-improvement-body strong {
  font-size: 13px;
}

.quality-improvement-body p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.55;
}

.quality-meta {
  font-size: 12px;
  margin: 6px 0 0;
}

.quality-empty {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 12px 14px;
}

.material-score.content {
  border: 1px solid color-mix(in srgb, var(--brand) 40%, transparent);
  color: var(--brand);
  background: color-mix(in srgb, var(--brand) 8%, transparent);
}

/* ================= 抽屉 · 投放效果 ================= */
.md-performance {
  border-left: 3px solid var(--brand);
}

.perf-kpis {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 6px;
}

.perf-kpi {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.perf-kpi span {
  font-size: 12px;
  color: var(--muted);
}

.perf-kpi strong {
  font-size: 16px;
  font-variant-numeric: tabular-nums;
}

.perf-kpi em {
  font-style: normal;
  font-size: 11px;
  font-weight: 600;
}

.perf-kpi em.up { color: var(--success); }
.perf-kpi em.down { color: var(--danger); }

.perf-period {
  font-size: 12px;
  margin: 2px 0 8px;
}

.perf-anomalies {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.perf-anomaly {
  font-size: 12px;
  color: var(--danger);
}

.perf-actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}

.bind-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bind-candidates {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 240px;
  overflow: auto;
}

.bind-candidate {
  appearance: none;
  border: 1px solid var(--border);
  background: none;
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  cursor: pointer;
  text-align: left;
}

.bind-candidate:hover {
  border-color: var(--brand);
}

.bind-title {
  font-size: 13px;
  font-weight: 600;
}

.bind-meta {
  font-size: 12px;
}

/* ================= 问题分组 ================= */
.md-issue-group {
  margin-bottom: 8px;
}

.md-issue-group-label {
  font-size: 12px;
  font-weight: 700;
  margin: 0 0 4px;
}

.md-issue-group-label.error { color: var(--danger); }
.md-issue-group-label.warn { color: var(--warning); }
.md-issue-group-label.info { color: var(--muted); }

/* ================= 分镜表单编辑 ================= */
.md-scene-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 8px;
}

.md-scene-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
}

.md-scene-form-thumb {
  width: 64px;
  height: 40px;
  border-radius: 6px;
  overflow: hidden;
  position: relative;
  flex-shrink: 0;
  background: var(--app-bg);
  display: flex;
  align-items: center;
  justify-content: center;
}

.md-scene-form-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.md-scene-color {
  width: 100%;
  height: 100%;
}

.md-scene-form-thumb em {
  position: absolute;
  left: 2px;
  bottom: 1px;
  font-size: 10px;
  font-style: normal;
  background: rgb(0 0 0 / 55%);
  color: #fff;
  border-radius: 4px;
  padding: 0 4px;
}

.md-scene-form-fields {
  flex: 1;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 72px;
  gap: 6px;
  min-width: 0;
}

.md-scene-form-actions {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.md-scene-form-actions button {
  appearance: none;
  border: 1px solid var(--border);
  background: none;
  border-radius: 4px;
  width: 24px;
  height: 22px;
  font-size: 12px;
  cursor: pointer;
  color: var(--muted);
}

.md-scene-form-actions button.danger {
  color: var(--danger);
}

.md-scene-form-actions button:disabled {
  opacity: 0.4;
  cursor: default;
}

.md-json-toggle {
  appearance: none;
  border: none;
  background: none;
  color: var(--brand);
  font-size: 12px;
  cursor: pointer;
  padding: 2px 0;
  margin-bottom: 6px;
}

/* ================= 对比与卡片增强 ================= */
.compare-table {
  display: flex;
  gap: 10px;
  overflow-x: auto;
}

.compare-col {
  min-width: 180px;
  flex: 1;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px;
}

.compare-cell {
  padding: 6px 4px;
  border-bottom: 1px dashed var(--border);
  font-size: 13px;
}

.compare-cell:last-child {
  border-bottom: none;
}

.compare-name {
  font-weight: 600;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.compare-corner {
  color: var(--muted);
  font-size: 12px;
}

.material-chip.roi {
  background: color-mix(in srgb, var(--brand) 16%, transparent);
  color: var(--brand);
}

.row-action.compare-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
  font-size: 12px;
  color: var(--muted);
}

.row-action.compare-toggle.checked {
  color: var(--brand);
}

.row-action.compare-toggle input {
  accent-color: var(--brand);
}

@media (max-width: 900px) {
  .overview-grid,
  .overview-grid.two {
    grid-template-columns: minmax(0, 1fr);
  }

  .perf-kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .pending-list {
    grid-template-columns: minmax(0, 1fr);
  }

  .md-scene-form-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>