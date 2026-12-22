<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

import { CircleCheck, Connection, Delete, EditPen, Plus, Refresh, RefreshLeft, Upload, View, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

import {
  checkDataQuality,
  cleanupAttachmentTables,
  createMetricAlert,
  createTask,
  deleteImportedTable,
  deleteMetricAlert,
  generateDemoData,
  getDataQuality,
  getImportHistory,
  getImportedTables,
  getMcpServers,
  getMetricAlerts,
  getSettings,
  getTasks,
  importData,
  previewImportFile,
  previewImportedTable,
  runMetricAlerts,
  setTaskMode,
  testDbConnection,
  testMcpServer,
  undoImportBatch,
  updateMcpServers,
  updateMetricAlert,
  updateSettings,
  updateTask,
} from '@/api'
import { ApiError, setSettingsToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import type {
  DataQualityResponse,
  DbTestResult,
  DemoDataResult,
  ImportBatchItem,
  ImportFilePreview,
  ImportPreview,
  ImportPreviewQuality,
  ImportResult,
  ImportedTableItem,
  McpServerProfile,
  McpTestResult,
  MetricAlertPayload,
  MetricAlertRule,
  MetricAlertsOverview,
  ScheduledTask,
  SettingsResponse,
  SettingsUpdate,
} from '@/api/types'

const settings = ref<SettingsResponse | null>(null)
const loading = ref(false)
const saving = ref(false)
const testingDb = ref(false)
let dbToast: { close: () => void } | null = null

const form = reactive({
  sql_timeout_sec: 10,
  sql_max_rows: 500,
  mysql_host: '',
  mysql_port: 3306,
  mysql_db: '',
  oceanengine_base_url: 'https://ad.oceanengine.com',
  oceanengine_access_token: '',
  oceanengine_advertiser_id: '',
  oceanengine_timeout_sec: 30,
})
const oeTokenClear = ref(false)

const baseline = ref('')

function formSnapshot(): string {
  return JSON.stringify(form)
}

const dirty = computed(
  () => !!settings.value && baseline.value !== '' && formSnapshot() !== baseline.value,
)

useUnsavedGuard({
  scope: 'datasource',
  label: '数据源配置',
  isDirty: () => dirty.value,
})

function applySettings(data: SettingsResponse): void {
  settings.value = data
  form.sql_timeout_sec = data.sql_timeout_sec
  form.sql_max_rows = data.sql_max_rows
  form.mysql_host = data.mysql_host
  form.mysql_port = data.mysql_port
  form.mysql_db = data.mysql_db
  form.oceanengine_base_url = data.oceanengine_base_url || 'https://ad.oceanengine.com'
  form.oceanengine_access_token = ''
  form.oceanengine_advertiser_id = data.oceanengine_advertiser_id || ''
  form.oceanengine_timeout_sec = data.oceanengine_timeout_sec || 30
  oeTokenClear.value = false
  baseline.value = formSnapshot()
}

async function load(): Promise<void> {
  loading.value = true
  try {
    applySettings(await getSettings())
  } catch (error) {
    if (await handleAuthError(error)) {
      loading.value = false
      await load()
      return
    }
    ElMessage.error(error instanceof Error ? error.message : '设置加载失败')
  } finally {
    loading.value = false
  }
}

/** 单机模式开启 SETTINGS_TOKEN 鉴权且令牌无效时，弹窗收集令牌并允许重试一次；账号模式 401 交给登录失效流程。 */
async function handleAuthError(error: unknown): Promise<boolean> {
  if (!(error instanceof ApiError) || error.status !== 401) return false
  if (useAuthStore().authEnabled) return false
  try {
    const { value } = await ElMessageBox.prompt(
      '后端已开启设置访问鉴权（SETTINGS_TOKEN），请输入访问令牌后重试。令牌仅保存在当前标签页。',
      '需要访问令牌',
      {
        confirmButtonText: '确认',
        cancelButtonText: '取消',
        inputType: 'password',
        inputPlaceholder: 'X-Settings-Token',
      },
    )
    if (value?.trim()) {
      setSettingsToken(value.trim())
      return true
    }
  } catch {
    /* 用户取消 */
  }
  return false
}

function validateForm(): string | null {
  if (form.sql_timeout_sec < 1 || form.sql_timeout_sec > 120) return '查询超时需在 1~120 秒之间'
  if (form.sql_max_rows < 1 || form.sql_max_rows > 5000) return '最大结果行数需在 1~5000 之间'
  if (!form.mysql_host.trim()) return '数据库主机不能为空'
  if (form.mysql_port < 1 || form.mysql_port > 65535) return '数据库端口需在 1~65535 之间'
  if (!form.mysql_db.trim()) return '数据库名不能为空'
  const oeBase = form.oceanengine_base_url.trim()
  if (oeBase && !/^https?:\/\//i.test(oeBase)) return '巨量引擎 API 地址需以 http:// 或 https:// 开头'
  if (form.oceanengine_timeout_sec < 5 || form.oceanengine_timeout_sec > 120) {
    return '巨量引擎请求超时需在 5~120 秒之间'
  }
  return null
}

async function save(silent = false): Promise<boolean> {
  // 防止快速连点造成多次保存请求互相覆盖
  if (saving.value) return false

  const message = validateForm()
  if (message) {
    if (!silent) ElMessage.warning(message)
    return false
  }

  const payload: SettingsUpdate = {
    sql_timeout_sec: form.sql_timeout_sec,
    sql_max_rows: form.sql_max_rows,
    mysql_host: form.mysql_host.trim(),
    mysql_port: form.mysql_port,
    mysql_db: form.mysql_db.trim(),
    oceanengine_base_url: form.oceanengine_base_url.trim() || 'https://ad.oceanengine.com',
    oceanengine_advertiser_id: form.oceanengine_advertiser_id.trim(),
    oceanengine_timeout_sec: form.oceanengine_timeout_sec,
  }
  const oeToken = form.oceanengine_access_token.trim()
  if (oeTokenClear.value) payload.oceanengine_access_token = '-'
  else if (oeToken) payload.oceanengine_access_token = oeToken

  saving.value = true
  try {
    applySettings(await updateSettings(payload))
    if (!silent) ElMessage.success('数据源设置已保存，新请求生效')
    window.dispatchEvent(new Event('ad-agent:settings-updated'))
    return true
  } catch (error) {
    if (await handleAuthError(error)) {
      applySettings(await updateSettings(payload))
      return true
    }
    ElMessage.error(error instanceof ApiError ? error.message : '请求失败，请稍后重试')
    return false
  } finally {
    saving.value = false
  }
}

function notifyDbTest(result: DbTestResult): void {
  const latency = result.latency_ms > 0 ? `延迟 ${result.latency_ms} ms` : '连接正常'
  dbToast?.close()
  dbToast = ElMessage({
    type: result.ok ? 'success' : 'error',
    message: result.ok
      ? `数据库连接成功 · ${latency}`
      : `数据库连接失败 · ${result.message || '请检查数据库配置'}`,
    duration: result.ok ? 2200 : 4200,
    showClose: !result.ok,
    grouping: true,
  })
}

/** 用当前（未保存的）表单值直接测连通性，便于先验证再保存 */
async function runDbTest(useForm: boolean): Promise<void> {
  // 同一时间只允许一次“保存 + 测试”，避免连点时请求重叠、提示反复出现
  if (testingDb.value || saving.value) return

  testingDb.value = true
  try {
    if (useForm) {
      // 先保存再测试：/settings/test-db 读取的是后端生效配置
      // 表单没有改动时不重复保存，直接测试当前后端配置
      const needsSave = !settings.value || dirty.value
      if (needsSave) {
        const saved = await save(true)
        if (!saved) return
      }
    }
    notifyDbTest(await testDbConnection())
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) {
      notifyDbTest({
        ok: false,
        latency_ms: 0,
        message: error instanceof Error ? error.message : '连接失败',
      })
    }
  } finally {
    testingDb.value = false
  }
}

onBeforeUnmount(() => {
  dbToast?.close()
  dbToast = null
})

/* ---------- 数据健康（新鲜度 / 空表 / 行数突变） ---------- */

const dataHealth = ref<DataQualityResponse | null>(null)
const dataHealthLoading = ref(false)
const dataHealthChecking = ref(false)
const dataHealthError = ref('')
let dataHealthSeq = 0

const dataHealthTone = computed(() => {
  if (!dataHealth.value) return 'idle'
  return dataHealth.value.issues.length ? 'warn' : 'ok'
})
const dataHealthBadgeText = computed(() => {
  if (!dataHealth.value) return ''
  const count = dataHealth.value.issues.length
  return count ? `${count} 项待关注` : '运行正常'
})

function healthTimeText(value?: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

async function loadDataHealth(): Promise<void> {
  const seq = ++dataHealthSeq
  dataHealthLoading.value = true
  dataHealthError.value = ''
  try {
    const result = await getDataQuality()
    if (seq !== dataHealthSeq) return
    dataHealth.value = result
    if (result.error) dataHealthError.value = result.error
  } catch (error) {
    if (seq !== dataHealthSeq) return
    dataHealthError.value = error instanceof Error ? error.message : '数据质量状态加载失败'
  } finally {
    if (seq === dataHealthSeq) dataHealthLoading.value = false
  }
}

async function runDataHealthCheck(): Promise<void> {
  if (dataHealthChecking.value) return
  dataHealthChecking.value = true
  dataHealthError.value = ''
  try {
    const result = await checkDataQuality()
    // 使更早发出的读取请求失效，避免旧结果覆盖刚检查出的结果
    dataHealthSeq += 1
    dataHealthLoading.value = false
    dataHealth.value = result
    if (result.error) {
      dataHealthError.value = result.error
      ElMessage.error(`数据质量检查失败：${result.error}`)
    } else if (result.issues.length) {
      ElMessage.warning(`检查完成：发现 ${result.issues.length} 项数据质量问题`)
    } else {
      ElMessage.success('检查完成：未发现数据质量问题')
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : '数据质量检查失败'
    dataHealthError.value = message
    ElMessage.error(message)
  } finally {
    dataHealthChecking.value = false
  }
}

onMounted(() => {
  void load()
  void loadMcp()
  void loadImported()
  void loadDemoTask()
  void loadDataHealth()
  void loadMetricAlerts()
})

/* ---------- 模拟数据（生成 + 每日定时） ---------- */

const DEMO_TASK_NAME = '每日生成模拟数据'
const DEMO_TASK_TIME = '05:00'
const demoGenerating = ref(false)
const demoResult = ref<DemoDataResult | null>(null)
const demoTask = ref<ScheduledTask | null>(null)
const demoSwitching = ref(false)
const demoAuto = computed(() => !!demoTask.value?.enabled)

async function loadDemoTask(): Promise<void> {
  try {
    const items = (await getTasks()).items
    demoTask.value = items.find((item) => item.execution_mode === 'demo') ?? null
  } catch {
    /* 任务接口不可用时只影响开关态展示 */
  }
}

async function runDemoGenerate(): Promise<void> {
  demoGenerating.value = true
  try {
    demoResult.value = await generateDemoData()
    ElMessage.success(
      `已生成 ${demoResult.value.stats} 行模拟数据（${demoResult.value.date_start} ~ ${demoResult.value.date_end}）`,
    )
    void loadDataHealth()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '生成失败')
    }
  } finally {
    demoGenerating.value = false
  }
}

async function toggleDemoAuto(value: boolean | string | number): Promise<void> {
  demoSwitching.value = true
  try {
    if (value) {
      let task = demoTask.value
      if (!task) {
        task = await createTask({
          name: DEMO_TASK_NAME,
          question: '生成模拟数据',
          frequency: 'daily',
          time: DEMO_TASK_TIME,
          enabled: true,
        })
        await setTaskMode(task.id, 'demo')
      } else {
        task = await updateTask(task.id, {
          name: task.name || DEMO_TASK_NAME,
          question: task.question || '生成模拟数据',
          frequency: (task.frequency || 'daily') as 'daily' | 'weekdays' | 'weekly',
          time: task.time || DEMO_TASK_TIME,
          enabled: true,
        })
      }
      demoTask.value = task
      ElMessage.success(`已开启：每天 ${demoTask.value.time || DEMO_TASK_TIME} 自动生成`)
    } else if (demoTask.value) {
      const task = demoTask.value
      await updateTask(task.id, {
        name: task.name || DEMO_TASK_NAME,
        question: task.question || '生成模拟数据',
        frequency: (task.frequency || 'daily') as 'daily' | 'weekdays' | 'weekly',
        time: task.time || DEMO_TASK_TIME,
        enabled: false,
      })
      demoTask.value = { ...task, enabled: false }
      ElMessage.success('已关闭每日自动生成')
    }
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '定时配置失败')
    }
    await loadDemoTask()
  } finally {
    demoSwitching.value = false
  }
}

/* ---------- 真实数据导入 ---------- */

const IMPORT_ACCEPT = '.csv,.tsv,.xlsx,.xls'
const IMPORT_PLATFORMS = [
  '巨量引擎',
  '巨量千川',
  '抖音',
  '快手',
  '小红书',
  '腾讯广告',
  '百度营销',
  '哔哩哔哩',
  '知乎',
  '微博',
]
/** 文件名里常见的平台标识，用于选择文件时自动补平台。 */
const PLATFORM_FILE_HINTS: { pattern: RegExp; platform: string }[] = [
  { pattern: /千川|qianchuan/i, platform: '巨量千川' },
  { pattern: /巨量|oceanengine|oe[_-]|ad\.oceanengine/i, platform: '巨量引擎' },
  { pattern: /douyin|抖音/i, platform: '抖音' },
  { pattern: /快手|kuaishou|ks[_-]/i, platform: '快手' },
  { pattern: /小红书|xiaohongshu|xhs|redbook/i, platform: '小红书' },
  { pattern: /腾讯|tencent|gdt|广点通/i, platform: '腾讯广告' },
  { pattern: /百度|baidu/i, platform: '百度营销' },
  { pattern: /哔哩|bilibili|b站/i, platform: '哔哩哔哩' },
  { pattern: /知乎|zhihu/i, platform: '知乎' },
  { pattern: /微博|weibo/i, platform: '微博' },
]

function guessPlatformFromFileName(name: string): string {
  return PLATFORM_FILE_HINTS.find((item) => item.pattern.test(name))?.platform || ''
}

/** 平台没填时按文件名猜一次，猜不到就让用户在按钮里手选 */
function fillPlatformFromFileName(fileName: string, silent = false): void {
  if (importPlatform.value.trim()) return
  const guessed = guessPlatformFromFileName(fileName)
  if (guessed) {
    importPlatform.value = guessed
    importResult.value = null
    if (!silent) ElMessage.info(`已按文件名识别平台：${guessed}`)
  }
}

const importDisplayName = ref('')
const importPlatform = ref('')
const importTarget = ref('')
const importResult = ref<ImportResult | null>(null)
const importedTables = ref<ImportedTableItem[]>([])
const cleaningAttachments = ref(false)
const attachmentTableCount = computed(
  () => importedTables.value.filter((item) => item.is_attachment).length,
)

const selectedImportTarget = computed(() =>
  importedTables.value.find((item) => item.table_name === importTarget.value),
)
const effectiveImportPlatform = computed(
  () => importPlatform.value.trim() || selectedImportTarget.value?.platform || '',
)
const autoMatchedTable = computed(() =>
  importedTables.value.find(
    (item) => item.platform && item.platform === importPlatform.value.trim(),
  ),
)

function onImportTargetChange(): void {
  importResult.value = null
  if (selectedImportTarget.value?.platform) {
    importPlatform.value = selectedImportTarget.value.platform
  }
}

function onImportPlatformChange(): void {
  importResult.value = null
}

async function loadImported(): Promise<void> {
  try {
    importedTables.value = (await getImportedTables()).items
  } catch {
    /* 静默：导入卡片不是本页主职责 */
  }
}

/** 从已有表行直接进入“追加今天数据”，避免再去下拉里找表 */
function prepareImport(item: ImportedTableItem): void {
  importTarget.value = item.table_name
  if (item.platform) importPlatform.value = item.platform
  importResult.value = null
  ElMessage.info(`已选择「${item.display_name || item.table_name}」，请选择要合并的文件`)
}

/* ---------- 导入确认向导：多文件队列 / 多 Sheet / 表头行 / 列映射 / 合计行 ---------- */

interface ImportMappingRow {
  original: string
  name: string
  hit: string
}

interface ImportQueueItem {
  uid: string
  file: File
  preview: ImportFilePreview | null
  previewLoading: boolean
  previewError: string
  sheet: string
  headerRow: number
  mapping: ImportMappingRow[]
  skipTotals: boolean
  status: 'pending' | 'importing' | 'done' | 'error'
  result: ImportResult | null
  error: string
}

/** 目标字段候选（对应的语义列名与后端列转写词典一致） */
const FIELD_OPTIONS: { value: string; label: string }[] = [
  { value: 'stat_date', label: '日期' },
  { value: 'plan_name', label: '计划名称' },
  { value: 'plan_id', label: '计划 ID' },
  { value: 'creative_name', label: '创意名称' },
  { value: 'channel', label: '渠道' },
  { value: 'platform', label: '平台' },
  { value: 'account_id', label: '账号 ID' },
  { value: 'account_name', label: '账号名称' },
  { value: 'customer_id', label: '客户 ID' },
  { value: 'customer_name', label: '客户名称' },
  { value: 'cost', label: '消耗' },
  { value: 'impression', label: '曝光量' },
  { value: 'click', label: '点击量' },
  { value: 'ctr', label: '点击率' },
  { value: 'conversion', label: '转化数' },
  { value: 'cvr', label: '转化率' },
  { value: 'leads', label: '线索数' },
  { value: 'revenue', label: '成交金额' },
  { value: 'roi', label: '投产比' },
  { value: 'cpl', label: '线索成本' },
  { value: 'cpm', label: '千次曝光成本' },
]
const FIELD_NAME_RE = /^[a-z][a-z0-9_]*$/
const HIT_LABELS: Record<string, string> = {
  dict: '词典匹配',
  existing: '沿用已登记',
  identifier: '原列名',
  fallback: '未识别',
  custom: '手动指定',
}

const importQueue = ref<ImportQueueItem[]>([])
const wizardVisible = ref(false)
const wizardIndex = ref(0)
let importUidSeed = 0

const currentImportItem = computed<ImportQueueItem | null>(
  () => importQueue.value[wizardIndex.value] ?? null,
)
const importing = computed(() => importQueue.value.some((item) => item.status === 'importing'))
const nextPendingIndex = computed(() =>
  importQueue.value.findIndex(
    (item, index) => index > wizardIndex.value && item.status === 'pending',
  ),
)
const queueDoneCount = computed(
  () => importQueue.value.filter((item) => item.status === 'done').length,
)

function hitLabel(hit: string): string {
  return HIT_LABELS[hit] ?? hit
}

function hitTagType(hit: string): 'success' | 'info' | 'warning' | 'danger' | 'primary' {
  if (hit === 'dict' || hit === 'existing') return 'success'
  if (hit === 'fallback') return 'warning'
  if (hit === 'custom') return 'primary'
  return 'info'
}

function qualityChips(quality: ImportPreviewQuality | undefined): { text: string; warn: boolean }[] {
  if (!quality) return []
  const chips: { text: string; warn: boolean }[] = []
  if (quality.date_start || quality.date_end) {
    chips.push({ text: `日期 ${quality.date_start || '—'} ~ ${quality.date_end || '—'}`, warn: false })
  }
  if (quality.missing_days > 0) {
    chips.push({ text: `区间内缺 ${quality.missing_days} 天数据`, warn: false })
  }
  if (quality.missing_date_rows > 0) {
    chips.push({ text: `空日期 ${quality.missing_date_rows} 行`, warn: true })
  }
  if (quality.invalid_date_rows > 0) {
    chips.push({ text: `非法日期 ${quality.invalid_date_rows} 行`, warn: true })
  }
  if (quality.future_date_rows > 0) {
    chips.push({ text: `未来日期 ${quality.future_date_rows} 行`, warn: true })
  }
  if (quality.duplicate_rows > 0) {
    chips.push({ text: `完全重复 ${quality.duplicate_rows} 行`, warn: true })
  }
  for (const item of quality.invalid_numeric) {
    chips.push({ text: `${item.label}含非数值 ${item.count} 个`, warn: true })
  }
  for (const item of quality.negative_values) {
    chips.push({ text: `${item.label}含负数 ${item.count} 个`, warn: true })
  }
  return chips
}

function headerRowLabel(item: ImportQueueItem, index: number): string {
  const row = item.preview?.raw_rows?.[index] ?? []
  const cells = row
    .map((cell) => (cell === null || cell === undefined ? '' : String(cell).trim()))
    .filter(Boolean)
  const joined = cells.slice(0, 5).join(' | ')
  const text = joined.length > 40 ? `${joined.slice(0, 40)}…` : joined
  return `第 ${index + 1} 行${text ? `：${text}` : '（空行）'}`
}

const headerRowOptions = computed(() => {
  const item = currentImportItem.value
  if (!item?.preview) return []
  return item.preview.raw_rows.map((_row, index) => ({
    value: index,
    label: headerRowLabel(item, index),
  }))
})

function mappingErrors(item: ImportQueueItem): string[] {
  const errors: string[] = []
  const counts = new Map<string, number>()
  for (const row of item.mapping) {
    const name = row.name.trim()
    if (!name) {
      errors.push(`「${row.original}」还没有填写目标字段`)
      continue
    }
    if (!FIELD_NAME_RE.test(name)) {
      errors.push(`字段名「${name}」不合法：需小写字母开头，只含小写字母、数字与下划线`)
      continue
    }
    counts.set(name, (counts.get(name) ?? 0) + 1)
  }
  for (const [name, count] of counts) {
    if (count > 1) errors.push(`字段名「${name}」重复出现 ${count} 次，每个字段名只能对应一列`)
  }
  return errors
}

const currentMappingErrors = computed(() =>
  currentImportItem.value ? mappingErrors(currentImportItem.value) : [],
)

const wizardPrimaryLabel = computed(() => {
  const item = currentImportItem.value
  if (!item) return '确认导入'
  if (item.status === 'importing') return '导入中…'
  if (item.status === 'done') return nextPendingIndex.value >= 0 ? '下一个文件' : '完成'
  if (item.status === 'error') return '重试导入'
  return '确认导入'
})

const wizardPrimaryDisabled = computed(() => {
  const item = currentImportItem.value
  if (!item) return true
  if (item.status === 'importing') return true
  if (item.status === 'done') return false
  if (item.status === 'error' && !item.preview) return true
  return !item.preview || item.previewLoading || currentMappingErrors.value.length > 0
})

function rememberImportedTable(result: ImportResult): void {
  // 导入后下一条对话自动带入这张表，避免“数据源导入的”仍被旧表/核心表抢走
  try {
    sessionStorage.setItem(
      'ad-agent:pending-imported-table',
      JSON.stringify({
        table_name: result.table_name,
        display_name: result.display_name,
        row_count: result.row_count,
      }),
    )
  } catch {
    /* localStorage 不可用时忽略，不阻塞导入 */
  }
}

/** 拉取预览：mode=auto 时由后端自动猜表头行；explicit 使用用户当前选中的表头行 */
async function loadImportPreview(
  item: ImportQueueItem,
  mode: 'auto' | 'explicit' = 'explicit',
): Promise<void> {
  item.previewLoading = true
  item.previewError = ''
  try {
    const preview = await previewImportFile(item.file, {
      sheetName: item.sheet || undefined,
      headerRow: mode === 'explicit' ? item.headerRow : undefined,
      platform: effectiveImportPlatform.value,
      tableName: importTarget.value || undefined,
    })
    item.preview = preview
    item.sheet = preview.sheet
    item.headerRow = preview.header_row
    item.mapping = preview.mapping.map((entry) => ({
      original: entry.original,
      name: entry.name,
      hit: entry.hit,
    }))
  } catch (error) {
    item.preview = null
    item.previewError = error instanceof Error ? error.message : '解析预览失败'
  } finally {
    item.previewLoading = false
  }
}

/** el-upload 自定义上传：不再直接入库，而是先把文件放进确认队列并打开预览向导 */
async function enqueueImportFile(options: { file: File }): Promise<void> {
  fillPlatformFromFileName(options.file.name, true)
  if (!effectiveImportPlatform.value.trim()) {
    ElMessage.warning('请先选择或输入平台，才能按平台合并到一张表')
    return
  }
  if (!wizardVisible.value) {
    importQueue.value = []
    wizardIndex.value = 0
  }
  const item: ImportQueueItem = {
    uid: `import-${++importUidSeed}`,
    file: options.file,
    preview: null,
    previewLoading: true,
    previewError: '',
    sheet: '',
    headerRow: 0,
    mapping: [],
    skipTotals: true,
    status: 'pending',
    result: null,
    error: '',
  }
  importQueue.value.push(item)
  wizardVisible.value = true
  void loadImportPreview(item, 'auto')
}

/** 切换工作表：表头行交给后端重新猜一次 */
function onWizardSheetChange(): void {
  const item = currentImportItem.value
  if (item) void loadImportPreview(item, 'auto')
}

function onWizardHeaderRowChange(): void {
  const item = currentImportItem.value
  if (item) void loadImportPreview(item, 'explicit')
}

function selectWizardFile(index: number): void {
  if (index === wizardIndex.value) return
  const target = importQueue.value[index]
  if (target && target.status === 'importing') return
  wizardIndex.value = index
}

function buildColumnMap(item: ImportQueueItem): Record<string, string> {
  const map: Record<string, string> = {}
  for (const row of item.mapping) {
    const name = row.name.trim()
    if (name) map[row.original] = name
  }
  return map
}

function advanceWizard(): void {
  if (nextPendingIndex.value >= 0) {
    wizardIndex.value = nextPendingIndex.value
    return
  }
  wizardVisible.value = false
}

async function confirmWizardImport(): Promise<void> {
  const item = currentImportItem.value
  if (!item || item.status === 'importing' || !item.preview) return
  const errors = mappingErrors(item)
  if (errors.length) {
    ElMessage.warning(errors[0])
    return
  }
  item.status = 'importing'
  item.error = ''
  try {
    const result = await importData(item.file, {
      platform: effectiveImportPlatform.value,
      tableName: importTarget.value || undefined,
      displayName: importDisplayName.value,
      merge: true,
      sheetName: item.preview.kind === 'excel' ? item.sheet : undefined,
      headerRow: item.headerRow,
      columnMap: buildColumnMap(item),
      skipTotalRows: item.skipTotals,
    })
    item.result = result
    item.status = 'done'
    importResult.value = result
    rememberImportedTable(result)
    const merged = result.fact && !result.fact.skipped ? result.fact.rows : 0
    const mergedTip = merged > 0 ? `，已并入分析主表 ${merged} 行` : ''
    ElMessage.success(
      result.created
        ? `已创建 ${result.table_name}，导入 ${result.imported_rows} 行${mergedTip}`
        : `已合并到 ${result.table_name}：导入 ${result.imported_rows} 行，替换旧数据 ${result.replaced_rows} 行${mergedTip}`,
    )
    importDisplayName.value = ''
    await loadImported()
    void loadDataHealth()
    if (nextPendingIndex.value < 0) {
      // 全部处理完：留在向导里展示结果，点「完成」关闭
    }
  } catch (error) {
    item.status = 'error'
    if (!(await handleAuthError(error))) {
      item.error = error instanceof Error ? error.message : '导入失败，请检查文件格式'
    }
  }
}

function onWizardPrimary(): void {
  const item = currentImportItem.value
  if (!item) return
  if (item.status === 'done') {
    advanceWizard()
    return
  }
  void confirmWizardImport()
}

function skipWizardFile(): void {
  const item = currentImportItem.value
  if (!item || item.status === 'importing') return
  advanceWizard()
}

function onWizardBeforeClose(done: () => void): void {
  if (importing.value) return
  done()
}

function onWizardClosed(): void {
  importQueue.value = []
  wizardIndex.value = 0
}

/* ---------- 指标异常巡检（业务指标主动提醒） ---------- */

const metricAlerts = ref<MetricAlertsOverview | null>(null)
const metricAlertsLoading = ref(false)
const metricAlertsRunning = ref(false)
const metricRuleDialogVisible = ref(false)
const metricRuleSaving = ref(false)
const metricRuleEditingId = ref('')
const metricRuleDraft = reactive({
  name: '',
  metric: 'cpl',
  op: 'gt',
  threshold: 120,
  scope_type: 'all',
  scope_value: '',
  consecutive_days: 1,
  enabled: true,
})

/** 选指标时给出更符合直觉的默认比较方向：成本类看「高于」、效率类看「低于」 */
const METRIC_ALERT_DEFAULT_OPS: Record<string, string> = {
  cpl: 'gt',
  cpm: 'gt',
  ctr: 'lt',
  cvr: 'lt',
  roi: 'lt',
  cost: 'gt',
  leads: 'lt',
  conversion: 'lt',
  revenue: 'lt',
}

const metricAlertBadgeText = computed(() => {
  if (!metricAlerts.value) return ''
  const last = metricAlerts.value.last_result
  if (!last) return '尚未巡检'
  if (last.error) return '巡检异常'
  return last.breaches.length ? `${last.breaches.length} 项超标` : '指标正常'
})

const metricAlertBadgeTone = computed(() => {
  const last = metricAlerts.value?.last_result
  if (!last) return ''
  if (last.error) return 'warn'
  return last.breaches.length ? 'warn' : 'ok'
})

async function loadMetricAlerts(): Promise<void> {
  metricAlertsLoading.value = true
  try {
    metricAlerts.value = await getMetricAlerts()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '指标巡检规则加载失败')
    }
  } finally {
    metricAlertsLoading.value = false
  }
}

function openMetricRuleDialog(rule?: MetricAlertRule): void {
  if (rule) {
    metricRuleEditingId.value = rule.id
    metricRuleDraft.name = rule.name
    metricRuleDraft.metric = rule.metric
    metricRuleDraft.op = rule.op
    metricRuleDraft.threshold = rule.threshold
    metricRuleDraft.scope_type = rule.scope_type
    metricRuleDraft.scope_value = rule.scope_value
    metricRuleDraft.consecutive_days = rule.consecutive_days
    metricRuleDraft.enabled = rule.enabled
  } else {
    metricRuleEditingId.value = ''
    metricRuleDraft.name = ''
    metricRuleDraft.metric = 'cpl'
    metricRuleDraft.op = 'gt'
    metricRuleDraft.threshold = 120
    metricRuleDraft.scope_type = 'all'
    metricRuleDraft.scope_value = ''
    metricRuleDraft.consecutive_days = 1
    metricRuleDraft.enabled = true
  }
  metricRuleDialogVisible.value = true
}

function onMetricRuleMetricChange(value: string): void {
  metricRuleDraft.op = METRIC_ALERT_DEFAULT_OPS[value] || 'gt'
}

function onMetricRuleScopeChange(): void {
  metricRuleDraft.scope_value = ''
}

function metricRulePayload(): MetricAlertPayload {
  return {
    name: metricRuleDraft.name.trim() || undefined,
    metric: metricRuleDraft.metric,
    op: metricRuleDraft.op,
    threshold: Number(metricRuleDraft.threshold),
    scope_type: metricRuleDraft.scope_type,
    scope_value: metricRuleDraft.scope_type === 'all' ? '' : metricRuleDraft.scope_value.trim(),
    consecutive_days: Number(metricRuleDraft.consecutive_days),
    enabled: metricRuleDraft.enabled,
  }
}

async function saveMetricRule(): Promise<void> {
  const payload = metricRulePayload()
  if (!(payload.threshold > 0)) {
    ElMessage.warning('阈值必须大于 0')
    return
  }
  if (payload.scope_type !== 'all' && !payload.scope_value) {
    ElMessage.warning(
      payload.scope_type === 'channel' ? '请选择要监控的渠道' : '请填写要监控的计划名称',
    )
    return
  }
  metricRuleSaving.value = true
  try {
    if (metricRuleEditingId.value) {
      await updateMetricAlert(metricRuleEditingId.value, payload)
    } else {
      await createMetricAlert(payload)
    }
    ElMessage.success(metricRuleEditingId.value ? '规则已更新' : '规则已添加')
    metricRuleDialogVisible.value = false
    await loadMetricAlerts()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '规则保存失败')
    }
  } finally {
    metricRuleSaving.value = false
  }
}

function ruleAsPayload(rule: MetricAlertRule, enabled: boolean): MetricAlertPayload {
  return {
    name: rule.name,
    metric: rule.metric,
    op: rule.op,
    threshold: rule.threshold,
    scope_type: rule.scope_type,
    scope_value: rule.scope_value,
    consecutive_days: rule.consecutive_days,
    enabled,
  }
}

async function toggleMetricRule(rule: MetricAlertRule, enabled: boolean): Promise<void> {
  try {
    await updateMetricAlert(rule.id, ruleAsPayload(rule, enabled))
    if (metricAlerts.value) {
      metricAlerts.value = {
        ...metricAlerts.value,
        rules: metricAlerts.value.rules.map((item) =>
          item.id === rule.id ? { ...item, enabled } : item,
        ),
      }
    }
    ElMessage.success(enabled ? '规则已启用' : '规则已停用')
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '操作失败')
    }
    await loadMetricAlerts()
  }
}

async function removeMetricRule(rule: MetricAlertRule): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除巡检规则「${rule.name}」？`, '删除规则', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await deleteMetricAlert(rule.id)
    ElMessage.success('规则已删除')
    await loadMetricAlerts()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '删除失败')
    }
  }
}

async function runMetricAlertCheck(): Promise<void> {
  if (metricAlertsRunning.value) return
  metricAlertsRunning.value = true
  try {
    const result = await runMetricAlerts()
    if (metricAlerts.value) {
      metricAlerts.value = { ...metricAlerts.value, last_result: result }
    }
    if (result.error) {
      ElMessage.error(`巡检失败：${result.error}`)
    } else if (result.breaches.length) {
      ElMessage.warning(`巡检完成：发现 ${result.breaches.length} 项指标超标`)
    } else {
      ElMessage.success('巡检完成：未发现指标超标')
    }
    await loadMetricAlerts()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '巡检失败')
    }
  } finally {
    metricAlertsRunning.value = false
  }
}

/* ---------- 导入表预览 ---------- */

const previewVisible = ref(false)
const previewLoading = ref(false)
const previewData = ref<ImportPreview | null>(null)
const PREVIEW_LIMIT = 20

/** 列头优先显示原始中文列名，无映射时退化字段名 */
function previewLabel(column: string): string {
  return previewData.value?.labels?.[column] ?? column
}

async function openPreview(item: ImportedTableItem): Promise<void> {
  previewData.value = null
  previewVisible.value = true
  previewLoading.value = true
  try {
    previewData.value = await previewImportedTable(item.table_name, PREVIEW_LIMIT)
  } catch (error) {
    previewVisible.value = false
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '预览失败')
    }
  } finally {
    previewLoading.value = false
  }
}

async function cleanupAttachments(): Promise<void> {
  if (cleaningAttachments.value) return
  try {
    await ElMessageBox.confirm(
      '仅清理原附件已过期或已被删除的临时表，仍在有效期内的附件表会自动保留。',
      '清理过期附件表？',
      { type: 'info', confirmButtonText: '开始清理', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  cleaningAttachments.value = true
  try {
    const result = await cleanupAttachmentTables()
    if (result.count > 0) {
      ElMessage.success(`已清理 ${result.count} 张过期附件表`)
    } else {
      ElMessage.info('当前附件仍在有效期内，没有需要清理的临时表')
    }
    await loadImported()
    void loadDataHealth()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清理附件临时表失败')
  } finally {
    cleaningAttachments.value = false
  }
}

async function removeImported(item: ImportedTableItem): Promise<void> {
  const name = item.display_name || item.table_name
  try {
    await ElMessageBox.confirm(
      item.is_attachment
        ? `删除附件临时表「${name}」（${item.row_count} 行）？原附件不受影响，删除后表内数据不可恢复。`
        : `删除导入表「${name}」（${item.row_count} 行）？表内数据与已并入分析主表的本表数据会一并移除，删除后不可恢复。`,
      item.is_attachment ? '删除附件临时表' : '删除导入表',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteImportedTable(item.table_name)
    ElMessage.success('已删除')
    if (importResult.value?.table_name === item.table_name) importResult.value = null
    await loadImported()
    void loadDataHealth()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

/* ---------- 导入记录与一键撤销 ---------- */

const importHistoryVisible = ref(false)
const importHistoryLoading = ref(false)
const importHistory = ref<ImportBatchItem[]>([])
const undoingBatchId = ref('')

function batchTimeText(value: string): string {
  return value ? value.slice(0, 16) : '—'
}

async function loadImportHistory(): Promise<void> {
  importHistoryLoading.value = true
  try {
    importHistory.value = await getImportHistory(30)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '导入记录加载失败')
  } finally {
    importHistoryLoading.value = false
  }
}

async function openImportHistory(): Promise<void> {
  importHistoryVisible.value = true
  await loadImportHistory()
}

async function undoImport(batch: ImportBatchItem): Promise<void> {
  if (undoingBatchId.value) return
  const tableName = batch.display_name || batch.table_name
  const actionText =
    batch.mode === 'merge_append'
      ? batch.replaced_rows > 0
        ? `将删除表「${tableName}」中 ${batch.dates.join('、') || '本次导入日期'} 的本次导入数据，并还原被替换的旧数据 ${batch.replaced_rows} 行，同时重建分析主表。`
        : `将删除表「${tableName}」中 ${batch.dates.join('、') || '本次导入日期'} 的数据，并同步从分析主表移除。`
      : `将删除表「${tableName}」（共 ${batch.total_rows || batch.imported_rows} 行），并同步从分析主表移除。`
  try {
    await ElMessageBox.confirm(`撤销这次导入？${actionText}撤销后不可恢复。`, '撤销导入', {
      type: 'warning',
      confirmButtonText: '撤销导入',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  undoingBatchId.value = batch.id
  try {
    const result = await undoImportBatch(batch.id)
    ElMessage.success(
      result.mode === 'merge_append'
        ? result.restored_rows > 0
          ? `已撤销：删除 ${result.removed_rows} 行，并还原被替换的旧数据 ${result.restored_rows} 行`
          : `已撤销：删除 ${result.removed_rows} 行（${result.dates.join('、') || '本次日期'}）`
        : `已撤销：已删除表 ${result.table_name}`,
    )
    if (importResult.value?.table_name === result.table_name) importResult.value = null
    await Promise.all([loadImported(), loadImportHistory()])
    void loadDataHealth()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '撤销失败')
    await loadImportHistory()
  } finally {
    undoingBatchId.value = ''
  }
}

/* ---------- MCP 外部工具 ---------- */

const mcpServers = ref<McpServerProfile[]>([])
const mcpLoading = ref(false)
const mcpTestingName = ref('')
const mcpTestResult = ref<{ name: string; result: McpTestResult } | null>(null)
const batchTesting = ref(false)
const mcpTestStatuses = ref<Record<string, McpTestResult>>({})

const mcpEditorVisible = ref(false)
const mcpEditingIndex = ref(-1)
const mcpSaving = ref(false)
const mcpDraft = reactive<McpServerProfile>({
  name: '',
  transport: 'stdio',
  command: '',
  args: [],
  env: {},
  url: '',
  headers: {},
  enabled: true,
  timeout_sec: 30,
  allowed_tools: [],
})
/** 列表型字段用多行文本编辑：一行一项 / KEY=VALUE */
const mcpArgsText = ref('')
const mcpEnvText = ref('')
const mcpHeadersText = ref('')
const mcpAllowedText = ref('')

async function loadMcp(): Promise<void> {
  mcpLoading.value = true
  try {
    mcpServers.value = (await getMcpServers()).items
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : 'MCP 服务加载失败')
    }
  } finally {
    mcpLoading.value = false
  }
}

/** 掩码值原样提交会把掩码存成真值：含 **** 的值提交空串，由后端继承旧密钥 */
function stripMasked(value: string): string {
  return value.includes('****') ? '' : value
}

function parseLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
}

function parseKeyValue(text: string): Record<string, string> {
  const map: Record<string, string> = {}
  for (const line of parseLines(text)) {
    const index = line.indexOf('=')
    if (index <= 0) continue
    const key = line.slice(0, index).trim()
    map[key] = stripMasked(line.slice(index + 1).trim())
  }
  return map
}

function formatKeyValue(map: Record<string, string>): string {
  return Object.entries(map)
    .map(([key, value]) => `${key}=${value}`)
    .join('\n')
}

function resetMcpDraft(): void {
  mcpDraft.name = ''
  mcpDraft.transport = 'stdio'
  mcpDraft.command = ''
  mcpDraft.args = []
  mcpDraft.env = {}
  mcpDraft.url = ''
  mcpDraft.headers = {}
  mcpDraft.enabled = true
  mcpDraft.timeout_sec = 30
  mcpDraft.allowed_tools = []
  mcpArgsText.value = ''
  mcpEnvText.value = ''
  mcpHeadersText.value = ''
  mcpAllowedText.value = ''
}

function openAddMcp(): void {
  mcpEditingIndex.value = -1
  resetMcpDraft()
  mcpEditorVisible.value = true
}

function openEditMcp(index: number): void {
  const server = mcpServers.value[index]
  if (!server) return
  mcpEditingIndex.value = index
  Object.assign(mcpDraft, JSON.parse(JSON.stringify(server)) as McpServerProfile)
  mcpArgsText.value = server.args.join('\n')
  mcpEnvText.value = formatKeyValue(server.env)
  mcpHeadersText.value = formatKeyValue(server.headers)
  mcpAllowedText.value = server.allowed_tools.join('\n')
  mcpEditorVisible.value = true
}

/** 飞书官方 MCP（stdio）：拿到企业应用 App ID/Secret 后替换占位即可 */
function fillFeishuTemplate(): void {
  mcpDraft.name = mcpDraft.name || 'feishu'
  mcpDraft.transport = 'stdio'
  mcpDraft.command = 'npx'
  mcpArgsText.value = ['-y', '@larksuiteoapi/lark-mcp', 'mcp', '-a', '<App ID>', '-s', '<App Secret>'].join('\n')
  mcpEnvText.value = ''
  ElMessage.info('已填入飞书模板：请到飞书开放平台创建企业应用，替换 <App ID> 与 <App Secret>')
}

/** 粘贴官方 mcp.json 片段（mcpServers / 单个 server 都支持）自动填表 */
const mcpJsonText = ref('')
const mcpJsonOpen = ref(false)

function pickMcpConfig(raw: unknown): { name: string; conf: Record<string, unknown> } | null {
  if (!raw || typeof raw !== 'object') return null
  const root = raw as Record<string, unknown>
  const servers = (root.mcpServers ?? root.servers) as Record<string, unknown> | undefined
  if (servers && typeof servers === 'object' && !Array.isArray(servers)) {
    const first = Object.keys(servers)[0]
    const conf = first ? (servers[first] as Record<string, unknown>) : undefined
    if (conf && typeof conf === 'object') return { name: first, conf }
  }
  if (typeof root.command === 'string' || typeof root.url === 'string') {
    return { name: '', conf: root }
  }
  const firstKey = Object.keys(root)[0]
  const value = firstKey ? root[firstKey] : undefined
  if (value && typeof value === 'object') {
    const conf = value as Record<string, unknown>
    if (typeof conf.command === 'string' || typeof conf.url === 'string') {
      return { name: firstKey, conf }
    }
  }
  return null
}

function applyMcpJson(): void {
  const raw = mcpJsonText.value.trim()
  if (!raw) return
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    ElMessage.error('JSON 解析失败，请检查是否多粘贴了注释或逗号')
    return
  }
  const picked = pickMcpConfig(parsed)
  if (!picked) {
    ElMessage.error('没找到 command 或 url 字段，这段内容不是 MCP 服务配置')
    return
  }
  const { name, conf } = picked
  if (name) mcpDraft.name = name
  const url =
    typeof conf.url === 'string'
      ? conf.url
      : typeof conf.serverUrl === 'string'
        ? conf.serverUrl
        : ''
  const args = Array.isArray(conf.args) ? conf.args.map((item) => String(item)) : []
  const env =
    conf.env && typeof conf.env === 'object' ? (conf.env as Record<string, unknown>) : {}
  const headers =
    conf.headers && typeof conf.headers === 'object'
      ? (conf.headers as Record<string, unknown>)
      : {}
  if (url) {
    mcpDraft.transport = 'http'
    mcpDraft.url = url
    mcpHeadersText.value = formatKeyValue(
      Object.fromEntries(Object.entries(headers).map(([key, value]) => [key, String(value)])),
    )
  } else {
    mcpDraft.transport = 'stdio'
    mcpDraft.command = typeof conf.command === 'string' ? conf.command : ''
    mcpArgsText.value = args.join('\n')
    mcpEnvText.value = formatKeyValue(
      Object.fromEntries(Object.entries(env).map(([key, value]) => [key, String(value)])),
    )
  }
  if (!mcpDraft.name.trim()) mcpDraft.name = 'mcp'
  mcpJsonOpen.value = false
  mcpJsonText.value = ''
  ElMessage.success(`已按 JSON 填好${name ? `「${name}」` : '配置'}，核对后保存即可`)
}

function validateMcpDraft(): string | null {
  if (!mcpDraft.name.trim()) return '服务名称不能为空'
  const duplicate = mcpServers.value.some(
    (item, index) => index !== mcpEditingIndex.value && item.name === mcpDraft.name.trim(),
  )
  if (duplicate) return `服务名称重复：${mcpDraft.name.trim()}`
  if (mcpDraft.transport === 'stdio' && !mcpDraft.command.trim()) return 'stdio 方式需要填写启动命令'
  if (mcpDraft.transport === 'http' && !/^https?:\/\//i.test(mcpDraft.url.trim())) {
    return 'HTTP 方式的地址需以 http:// 或 https:// 开头'
  }
  return null
}

async function saveMcp(): Promise<void> {
  const message = validateMcpDraft()
  if (message) {
    ElMessage.warning(message)
    return
  }
  mcpSaving.value = true
  try {
    const draft: McpServerProfile = {
      ...mcpDraft,
      name: mcpDraft.name.trim(),
      command: mcpDraft.command.trim(),
      args: parseLines(mcpArgsText.value),
      env: parseKeyValue(mcpEnvText.value),
      url: mcpDraft.url.trim(),
      headers: parseKeyValue(mcpHeadersText.value),
      allowed_tools: parseLines(mcpAllowedText.value),
    }
    const next = [...mcpServers.value]
    if (mcpEditingIndex.value >= 0) {
      // env/headers 只按编辑框内容提交：掩码项已由 parseKeyValue 转成空串（后端继承旧密钥），
      // 被删除的键不能从 old 里合并回来——否则掩码字面量会被存成真密钥，且永远删不掉
      next[mcpEditingIndex.value] = draft
    } else {
      next.push(draft)
    }
    mcpServers.value = (await updateMcpServers(next)).items
    mcpEditorVisible.value = false
    ElMessage.success('MCP 服务已保存')
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof ApiError ? error.message : '保存失败，请稍后重试')
    }
  } finally {
    mcpSaving.value = false
  }
}

async function removeMcp(index: number): Promise<void> {
  const server = mcpServers.value[index]
  if (!server) return
  try {
    await ElMessageBox.confirm(
      `删除 MCP 服务「${server.name}」？删除后域外问题不再路由到该服务的工具。`,
      '删除 MCP 服务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const next = mcpServers.value.filter((_, i) => i !== index)
    mcpServers.value = (await updateMcpServers(next)).items
    ElMessage.success('已删除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

async function toggleMcp(index: number): Promise<void> {
  const next = [...mcpServers.value]
  next[index] = { ...next[index], enabled: !next[index].enabled }
  try {
    mcpServers.value = (await updateMcpServers(next)).items
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '切换状态失败')
  }
}

function rememberMcpTest(name: string, result: McpTestResult): void {
  mcpTestStatuses.value = { ...mcpTestStatuses.value, [name]: result }
}

async function runMcpTest(index: number): Promise<void> {
  const server = mcpServers.value[index]
  if (!server) return
  mcpTestingName.value = server.name
  mcpTestResult.value = null
  try {
    const result = await testMcpServer(server.name)
    rememberMcpTest(server.name, result)
    mcpTestResult.value = { name: server.name, result }
  } catch (error) {
    if (!(await handleAuthError(error))) {
      const result: McpTestResult = {
        ok: false,
        latency_ms: 0,
        tools: [],
        error: error instanceof Error ? error.message : '连接失败',
      }
      rememberMcpTest(server.name, result)
      mcpTestResult.value = { name: server.name, result }
    }
  } finally {
    mcpTestingName.value = ''
  }
}

/** 一键测试数据库和全部启用的 MCP 服务，结果保留在每行状态里 */
async function runAllTests(): Promise<void> {
  if (batchTesting.value || mcpTestingName.value || testingDb.value || saving.value) return
  const targets = mcpServers.value.filter((server) => server.enabled)

  batchTesting.value = true
  const failed: string[] = []
  let passed = 0
  try {
    // 数据库测试读取后端已保存的配置；表单有改动时先静默保存
    if (!settings.value || dirty.value) {
      const saved = await save(true)
      if (!saved) {
        ElMessage.warning('数据库配置保存失败，已取消一键测试')
        return
      }
    }

    testingDb.value = true
    try {
      const dbResult = await testDbConnection()
      if (dbResult.ok) passed += 1
      else failed.push('数据库')
    } catch {
      failed.push('数据库')
    } finally {
      testingDb.value = false
    }

    for (const server of targets) {
      mcpTestingName.value = server.name
      try {
        const result = await testMcpServer(server.name)
        rememberMcpTest(server.name, result)
        if (result.ok) passed += 1
        else failed.push(server.name)
      } catch (error) {
        rememberMcpTest(server.name, {
          ok: false,
          latency_ms: 0,
          tools: [],
          error: error instanceof Error ? error.message : '连接失败',
        })
        failed.push(server.name)
      }
    }
  } finally {
    mcpTestingName.value = ''
    testingDb.value = false
    batchTesting.value = false
  }

  const total = 1 + targets.length
  if (!failed.length) {
    ElMessage({
      type: 'success',
      message: `已测试 ${total} 项服务（数据库 + MCP），全部通过`,
      duration: 2600,
      grouping: true,
    })
    return
  }
  ElMessage({
    type: passed ? 'warning' : 'error',
    message: `已测试 ${total} 项服务：${passed} 个通过，${failed.length} 个失败（${failed.join('、')}）`,
    duration: 4600,
    showClose: true,
    grouping: true,
  })
}
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>数据源</h1>
          <p>保存后对新请求生效。</p>
        </div>
        <div class="page-actions">
          <el-tag
            size="small"
            type="warning"
            effect="light"
            class="dirty-tag"
            :class="{ show: dirty }"
          >未保存</el-tag>
          <el-button
            :loading="loading"
            :disabled="testingDb || batchTesting"
            @click="load"
          >重置</el-button>
          <el-button
            class="batch-test-button"
            title="测试数据库和全部启用的 MCP 服务"
            :loading="batchTesting"
            :disabled="batchTesting || Boolean(mcpTestingName) || testingDb || saving"
            @click="runAllTests"
          >
            一键测试
          </el-button>
          <el-button
            type="primary"
            :loading="saving"
            :disabled="!dirty || saving || testingDb || batchTesting"
            @click="save()"
          >
            保存设置
          </el-button>
        </div>
      </header>

      <el-form label-position="top" class="settings-form">
        <div class="settings-columns">
          <section class="settings-card">
            <div class="settings-card-head">
              <h2>数据库</h2>
              <el-button
                size="small"
                :loading="testingDb"
                :disabled="saving || batchTesting"
                @click="runDbTest(true)"
              >
                测试数据库
              </el-button>
            </div>

            <el-form-item label="主机">
              <el-input v-model="form.mysql_host" placeholder="127.0.0.1" />
            </el-form-item>
            <div class="form-grid">
              <el-form-item label="端口">
                <el-input-number
                  v-model="form.mysql_port"
                  :min="1"
                  :max="65535"
                  controls-position="right"
                  class="full-width"
                />
              </el-form-item>
              <el-form-item label="数据库">
                <el-input v-model="form.mysql_db" placeholder="ad_agent" />
              </el-form-item>
            </div>
            <div class="field-hint">
              <span>只读账号用于执行 SQL，写账号仅用于初始化数据</span>
            </div>
          </section>

          <section class="settings-card">
            <div class="settings-card-head">
              <h2>查询约束</h2>
              <span class="muted">只读执行与自动 LIMIT</span>
            </div>

            <el-form-item label="SQL 超时（秒）">
              <el-input-number
                v-model="form.sql_timeout_sec"
                :min="1"
                :max="120"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
            <el-form-item label="最大结果行数">
              <el-input-number
                v-model="form.sql_max_rows"
                :min="1"
                :max="5000"
                :step="50"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
            <div class="field-hint">
              <span>超出最大行数的结果会被自动截断，避免拖慢页面</span>
            </div>
          </section>
        </div>
      </el-form>

      <section class="settings-card oceanengine-card">
        <div class="settings-card-head">
          <h2>巨量引擎 API</h2>
          <el-tag
            size="small"
            :type="settings?.oceanengine_access_token_configured && settings?.oceanengine_advertiser_id ? 'success' : 'warning'"
            effect="light"
          >
            {{
              settings?.oceanengine_access_token_configured && settings?.oceanengine_advertiser_id
                ? '已配置'
                : '未配置完整'
            }}
          </el-tag>
        </div>
        <div class="settings-columns">
          <div>
            <el-form-item label="API 地址">
              <el-input
                v-model="form.oceanengine_base_url"
                placeholder="https://ad.oceanengine.com"
                autocomplete="off"
              />
            </el-form-item>
            <el-form-item label="访问令牌（Access-Token）">
              <el-input
                v-model="form.oceanengine_access_token"
                type="password"
                show-password
                name="oceanengine-access-token"
                autocomplete="new-password"
                :placeholder="
                  settings?.oceanengine_access_token_configured
                    ? `已保存：${settings.oceanengine_access_token_masked || '****'}（留空表示不修改）`
                    : '填写巨量引擎开放平台 Access-Token'
                "
              />
              <div v-if="oeTokenClear" class="field-hint">
                <span>保存后将清除已保存的访问令牌。</span>
              </div>
            </el-form-item>
            <div v-if="settings?.oceanengine_access_token_configured" class="field-hint">
              <span>
                令牌只回显掩码，留空保存不会覆盖。
                <el-button link type="primary" size="small" @click="oeTokenClear = !oeTokenClear">
                  {{ oeTokenClear ? '取消清除' : '清除已保存令牌' }}
                </el-button>
              </span>
            </div>
          </div>
          <div>
            <el-form-item label="广告主 ID（advertiser_id）">
              <el-input
                v-model="form.oceanengine_advertiser_id"
                placeholder="巨量引擎广告账户 ID"
                maxlength="64"
                autocomplete="off"
              />
            </el-form-item>
            <el-form-item label="请求超时（秒）">
              <el-input-number
                v-model="form.oceanengine_timeout_sec"
                :min="5"
                :max="120"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
            <div class="field-hint">
              <span>配置后在「定时任务」新建同步任务，数据源选择「巨量引擎（真实 API）」即可拉取投放数据。</span>
            </div>
          </div>
        </div>
      </section>

      <section class="settings-card data-health-card">
        <div class="settings-card-head">
          <div class="data-health-title">
            <h2>数据健康</h2>
            <span
              v-if="dataHealthBadgeText"
              class="data-health-badge"
              :class="dataHealthTone"
              role="status"
            >
              {{ dataHealthBadgeText }}
            </span>
          </div>
          <div class="data-health-actions">
            <span v-if="dataHealth?.checked_at" class="muted data-health-time">
              检查于 {{ healthTimeText(dataHealth.checked_at) }}
            </span>
            <el-button
              size="small"
              :loading="dataHealthLoading"
              :disabled="dataHealthChecking"
              @click="loadDataHealth"
            >
              <el-icon><Refresh /></el-icon>刷新
            </el-button>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="dataHealthChecking"
              :disabled="dataHealthLoading && !dataHealth"
              @click="runDataHealthCheck"
            >
              立即检查
            </el-button>
          </div>
        </div>

        <div v-if="dataHealthLoading && !dataHealth" class="data-health-skeleton" aria-label="正在加载数据质量状态">
          <el-skeleton :rows="2" animated />
        </div>
        <div v-else-if="dataHealthError" class="data-health-error" role="alert">
          <span>{{ dataHealthError }}</span>
          <el-button size="small" text type="primary" @click="loadDataHealth">重试</el-button>
        </div>
        <div v-else-if="!dataHealth" class="data-health-empty">
          <span class="muted">尚未获取数据质量状态</span>
          <el-button size="small" @click="loadDataHealth">刷新</el-button>
        </div>
        <template v-else>
          <div v-if="!dataHealth.issues.length" class="data-health-ok">
            <el-icon :size="16"><CircleCheck /></el-icon>
            <span>当前未发现新鲜度、空表或行数突变问题；系统每天会自动检查一次并通知管理员。</span>
          </div>
          <div v-else class="data-health-issues">
            <article
              v-for="(issue, index) in dataHealth.issues"
              :key="`${issue.code}-${issue.table}-${index}`"
              class="data-health-issue"
            >
              <el-icon class="data-health-issue-icon" :size="16" aria-hidden="true">
                <WarningFilled />
              </el-icon>
              <div class="data-health-issue-body">
                <div class="data-health-issue-head">
                  <strong class="data-health-issue-title">{{ issue.title }}</strong>
                  <code v-if="issue.table" class="data-health-issue-table">{{ issue.table }}</code>
                </div>
                <p>{{ issue.detail }}</p>
              </div>
            </article>
          </div>
        </template>
      </section>

      <section class="settings-card metric-alert-card">
        <div class="settings-card-head">
          <div class="data-health-title">
            <h2>指标异常巡检</h2>
            <span
              v-if="metricAlertBadgeText"
              class="data-health-badge"
              :class="metricAlertBadgeTone"
              role="status"
            >
              {{ metricAlertBadgeText }}
            </span>
          </div>
          <div class="data-health-actions">
            <span v-if="metricAlerts?.last_result?.checked_at" class="muted data-health-time">
              最近巡检 {{ healthTimeText(metricAlerts.last_result.checked_at) }}
            </span>
            <el-button size="small" type="primary" plain :icon="Plus" @click="openMetricRuleDialog()">
              添加规则
            </el-button>
            <el-button
              size="small"
              :loading="metricAlertsRunning"
              :disabled="metricAlertsLoading && !metricAlerts"
              @click="runMetricAlertCheck"
            >
              立即巡检
            </el-button>
          </div>
        </div>
        <p class="field-hint metric-alert-hint">
          <span>
            每天自动按规则扫描最新数据日：连续超标才提醒，结果写入站内通知并按 webhook 设置外发。例：线索成本 &gt; 120，连续 2 天。也可以直接在对话框说「加一条预警：线索成本连续 3 天超过 120」添加规则，或说「删除抖音 ROI 预警」删除对应规则。
          </span>
        </p>
        <div v-if="metricAlertsLoading && !metricAlerts" class="data-health-skeleton">
          <el-skeleton :rows="2" animated />
        </div>
        <template v-else-if="metricAlerts">
          <div v-if="!metricAlerts.rules.length" class="data-health-ok">
            <span>还没有巡检规则，点击右上角「添加规则」创建一条。</span>
          </div>
          <div v-else class="metric-rule-list">
            <div v-for="rule in metricAlerts.rules" :key="rule.id" class="metric-rule-row">
              <div class="metric-rule-main">
                <div class="metric-rule-title">
                  <strong>{{ rule.name }}</strong>
                  <el-tag size="small" :type="rule.enabled ? 'success' : 'info'" effect="light">
                    {{ rule.enabled ? '启用中' : '已停用' }}
                  </el-tag>
                </div>
                <span class="muted">{{ rule.description }}</span>
              </div>
              <div class="metric-rule-actions">
                <el-switch
                  :model-value="rule.enabled"
                  size="small"
                  @change="(val: string | number | boolean) => toggleMetricRule(rule, Boolean(val))"
                />
                <el-button size="small" :icon="EditPen" @click="openMetricRuleDialog(rule)" />
                <el-button size="small" type="danger" plain :icon="Delete" @click="removeMetricRule(rule)" />
              </div>
            </div>
          </div>

          <div v-if="metricAlerts.last_result" class="metric-alert-result">
            <template v-if="metricAlerts.last_result.error">
              <p class="metric-alert-error">{{ metricAlerts.last_result.error }}</p>
            </template>
            <template v-else-if="metricAlerts.last_result.breaches.length">
              <div class="metric-alert-result-head">
                <strong>
                  最近巡检（数据日 {{ metricAlerts.last_result.data_date || '—' }}）发现
                  {{ metricAlerts.last_result.breaches.length }} 项超标
                </strong>
                <span v-if="metricAlerts.last_result.notified" class="muted">
                  本次新推送 {{ metricAlerts.last_result.notified }} 条通知
                </span>
              </div>
              <ul class="metric-breach-list">
                <li
                  v-for="(breach, index) in metricAlerts.last_result.breaches"
                  :key="`${breach.rule_id}-${breach.object_name}-${index}`"
                >
                  <el-icon color="var(--el-color-warning)"><WarningFilled /></el-icon>
                  <span>{{ breach.message }}</span>
                </li>
              </ul>
            </template>
            <p v-else class="muted metric-alert-ok">
              最近巡检（数据日 {{ metricAlerts.last_result.data_date || '—' }}）未发现超标。
            </p>
          </div>
        </template>
      </section>

      <section class="settings-card import-card">
        <div class="settings-card-head">
          <h2>导入真实数据</h2>
          <div class="import-head-actions">
            <span class="muted">同一平台每天导入一次，自动按日期合并到一张表</span>
            <el-button size="small" plain @click="openImportHistory">
              <el-icon><RefreshLeft /></el-icon>导入记录
            </el-button>
            <el-button
              v-if="attachmentTableCount"
              size="small"
              plain
              :loading="cleaningAttachments"
              title="仅清理原附件已过期或已删除的临时表，保留仍在有效期内的附件表"
              @click="cleanupAttachments"
            >
              <el-icon><Delete /></el-icon>清理过期附件表
            </el-button>
          </div>
        </div>

        <div class="import-controls">
          <div class="import-field import-platform">
            <span class="import-label">平台 <em>*</em></span>
            <el-select
              v-model="importPlatform"
              filterable
              allow-create
              default-first-option
              placeholder="选择或输入平台"
              class="full-width"
              @change="onImportPlatformChange"
            >
              <el-option
                v-for="platform in IMPORT_PLATFORMS"
                :key="platform"
                :label="platform"
                :value="platform"
              />
            </el-select>
          </div>
          <div class="import-field import-target">
            <span class="import-label">导入到</span>
            <el-select
              v-model="importTarget"
              clearable
              placeholder="自动匹配平台表"
              class="full-width"
              @change="onImportTargetChange"
            >
              <el-option label="自动（同一平台一张表）" value="" />
              <el-option
                v-for="item in importedTables"
                :key="item.table_name"
                :label="`${item.display_name || item.table_name} · ${item.table_name}${item.platform ? '' : '（未标记平台）'}`"
                :value="item.table_name"
              />
            </el-select>
          </div>
          <div class="import-field import-name">
            <span class="import-label">展示名</span>
            <el-input
              v-model="importDisplayName"
              placeholder="可选，如：巨量引擎投放"
              maxlength="64"
            />
          </div>
          <el-upload
            :accept="IMPORT_ACCEPT"
            :show-file-list="false"
            :http-request="enqueueImportFile"
            :disabled="importing"
            multiple
            class="import-uploader"
          >
            <el-button type="primary" plain :loading="importing">
              <el-icon><Upload /></el-icon>{{ importing ? '导入中…' : '选择文件导入' }}
            </el-button>
          </el-upload>
        </div>
        <div class="field-hint">
          <span>
            支持一次选多个 Excel/CSV 文件：先预览确认工作表、表头行与列映射，再导入；按「平台 + 日期」合并，同一天重复导入会覆盖当天数据。
          </span>
        </div>
        <div class="field-hint">
          <span>把文件放进 <code>config/import_drop/</code> 约 30 秒内自动入库。</span>
        </div>
        <div
          v-if="importPlatform && autoMatchedTable && !importTarget && !importResult"
          class="field-hint import-match-hint"
        >
          <span>将合并到已有表 <code>{{ autoMatchedTable.table_name }}</code>（{{ autoMatchedTable.row_count }} 行）</span>
        </div>
        <div v-if="selectedImportTarget && !selectedImportTarget.platform" class="field-hint import-warn-hint">
          <span>该表未标记平台，将按上方平台归组。</span>
        </div>

        <div v-if="importResult" class="callout import-result">
          <strong>
            {{ importResult.created ? '已创建' : '已合并' }}
            {{ importResult.display_name }} → 表 {{ importResult.table_name }}
          </strong>
          <p class="muted">
            本次 {{ importResult.imported_rows }} 行<template v-if="importResult.replaced_rows">，
            替换同日期旧数据 {{ importResult.replaced_rows }} 行</template>；表内共 {{ importResult.row_count }} 行
          </p>
          <p v-if="importResult.dates.length" class="muted">
            覆盖日期：{{ importResult.dates.join('、') }}
          </p>
          <p v-if="importResult.fact && !importResult.fact.skipped && importResult.fact.rows" class="muted fact-note">
            已自动并入分析主表：{{ importResult.fact.rows }} 行 /
            {{ importResult.fact.plans || 0 }} 个计划。
          </p>
          <p v-else-if="importResult.fact && importResult.fact.skipped" class="muted fact-note">
            未并入分析主表：{{ importResult.fact.reason || '该数据源被标记为演示数据' }}
          </p>
          <p class="muted">以后导入同一平台会自动合并进这张表。</p>
          <div class="import-mapping">
            <span v-for="col in importResult.columns" :key="col.name" class="import-map-chip">
              {{ col.original }} → <code>{{ col.name }}</code>
            </span>
          </div>
        </div>

        <div v-if="importedTables.length" class="import-list">
          <div v-for="item in importedTables" class="import-row">
            <div class="import-row-main">
              <div class="import-row-title">
                <strong>{{ item.display_name || item.table_name }}</strong>
                <el-tag v-if="item.platform" size="small" effect="plain" round>
                  {{ item.platform }}
                </el-tag>
                <el-tooltip
                  v-if="item.is_attachment"
                  content="由对话附件转出的临时表，原附件过期或删除后会自动清理"
                  placement="top"
                  :show-after="0"
                  :enterable="false"
                  :hide-after="0"
                >
                  <el-tag size="small" type="warning" effect="plain" round>附件临时表</el-tag>
                </el-tooltip>
              </div>
              <span class="muted">
                {{ item.table_name }} · {{ item.row_count }} 行 ·
                {{ item.is_attachment ? '随原附件过期自动清理' : item.source_file || '手工导入' }}
              </span>
            </div>
            <div class="import-row-actions">
              <el-button v-if="!item.is_attachment" size="small" @click="prepareImport(item)">追加数据</el-button>
              <el-button
                size="small"
                :icon="View"
                type="primary"
                plain
                @click="openPreview(item)"
              >
                预览
              </el-button>
              <el-button
                size="small"
                :icon="Delete"
                type="danger"
                plain
                :title="`删除 ${item.display_name || item.table_name}`"
                :aria-label="`删除 ${item.display_name || item.table_name}`"
                @click="removeImported(item)"
              />
            </div>
          </div>
        </div>
      </section>

      <el-dialog v-model="importHistoryVisible" title="导入记录" width="760px" append-to-body>
        <div class="import-history-body">
          <div class="import-history-head">
            <span class="muted">
              每个表只支持撤销最近一次成功导入；覆盖旧数据的追加导入会自动备份被替换旧行（上限 2 万行），撤销时一并还原；整表覆盖导入需重新导入原文件修正。
            </span>
            <el-button size="small" :icon="Refresh" :loading="importHistoryLoading" @click="loadImportHistory">
              刷新
            </el-button>
          </div>
          <div v-if="importHistoryLoading && !importHistory.length" class="import-history-loading">
            <el-skeleton :rows="4" animated />
          </div>
          <el-empty v-else-if="!importHistory.length" :image-size="56" description="还没有导入记录" />
          <div v-else class="import-history-list">
            <div
              v-for="batch in importHistory"
              :key="batch.id"
              class="import-history-row"
              :class="{ 'is-undone': batch.undone }"
            >
              <div class="import-history-main">
                <div class="import-history-title">
                  <strong>
                    {{ batch.filename || '导入文件' }}<template v-if="batch.sheet_name"> · {{ batch.sheet_name }}</template>
                  </strong>
                  <el-tag size="small" effect="plain">{{ batch.mode_label || batch.mode }}</el-tag>
                  <el-tag v-if="batch.undone" size="small" type="info" effect="plain">已撤销</el-tag>
                </div>
                <span class="muted">
                  {{ batch.display_name || batch.table_name }} · {{ batch.table_name }}
                  <template v-if="batch.platform"> · {{ batch.platform }}</template>
                  · 本次 {{ batch.imported_rows }} 行<template v-if="batch.replaced_rows">（替换旧数据 {{ batch.replaced_rows }} 行）</template>
                  · 表内共 {{ batch.total_rows }} 行
                </span>
                <span class="muted">
                  {{ batchTimeText(batch.created_at) }}<template v-if="batch.operator"> · {{ batch.operator }}</template>
                  <template v-if="batch.dates.length"> · 日期 {{ batch.dates.join('、') }}</template>
                </span>
              </div>
              <div class="import-history-actions">
                <el-button
                  v-if="!batch.undone && batch.can_undo"
                  size="small"
                  type="danger"
                  plain
                  :icon="RefreshLeft"
                  :loading="undoingBatchId === batch.id"
                  :disabled="Boolean(undoingBatchId) && undoingBatchId !== batch.id"
                  @click="undoImport(batch)"
                >
                  撤销
                </el-button>
                <el-tooltip
                  v-else-if="!batch.undone"
                  :content="batch.undo_reason || '该批次不可撤销'"
                  placement="top"
                  :show-after="0"
                  :enterable="false"
                  :hide-after="0"
                >
                  <span class="import-history-locked">
                    <el-button size="small" disabled>撤销</el-button>
                  </span>
                </el-tooltip>
                <span v-else class="muted import-history-undone-at">
                  {{ batchTimeText(batch.undone_at) }} 撤销
                </span>
              </div>
            </div>
          </div>
        </div>
      </el-dialog>

      <el-dialog
        v-model="previewVisible"
        :title="previewData ? `预览 ${previewData.display_name || previewData.table_name}` : '预览'"
        width="72%"
        top="6vh"
        append-to-body
      >
        <div v-loading="previewLoading" class="preview-body">
          <el-table
            v-if="previewData"
            :data="previewData.rows"
            size="small"
            border
            stripe
            max-height="60vh"
          >
            <el-table-column
              v-for="column in previewData.columns"
              :key="column"
              :prop="column"
              :label="previewLabel(column)"
              min-width="120"
              show-overflow-tooltip
            />
          </el-table>
          <p v-if="previewData" class="muted preview-note">
            共 {{ previewData.row_count }} 行，预览前 {{ previewData.rows.length }} 行
          </p>
        </div>
      </el-dialog>

      <el-dialog
        v-model="wizardVisible"
        title="确认导入设置"
        width="860px"
        top="5vh"
        :close-on-click-modal="false"
        :before-close="onWizardBeforeClose"
        @closed="onWizardClosed"
        append-to-body
      >
        <div class="import-wizard">
          <div v-if="importQueue.length > 1" class="wizard-files">
            <button
              v-for="(entry, index) in importQueue"
              :key="entry.uid"
              type="button"
              class="wizard-file-chip"
              :class="{
                active: index === wizardIndex,
                done: entry.status === 'done',
                failed: entry.status === 'error',
              }"
              @click="selectWizardFile(index)"
            >
              <span class="wizard-file-name">{{ entry.file.name }}</span>
              <span class="wizard-file-state">
                {{
                  entry.status === 'done'
                    ? '已导入'
                    : entry.status === 'error'
                      ? '失败'
                      : entry.status === 'importing'
                        ? '导入中'
                        : '待导入'
                }}
              </span>
            </button>
          </div>

          <template v-if="currentImportItem">
            <div v-if="currentImportItem.error" class="wizard-error" role="alert">
              <span>{{ currentImportItem.error }}</span>
            </div>
            <div v-if="currentImportItem.previewLoading" class="wizard-loading">
              <el-skeleton :rows="4" animated />
            </div>
            <div v-else-if="currentImportItem.previewError" class="wizard-error" role="alert">
              <span>{{ currentImportItem.previewError }}</span>
              <el-button
                size="small"
                text
                type="primary"
                @click="loadImportPreview(currentImportItem, 'auto')"
              >
                重试
              </el-button>
            </div>
            <template v-else-if="currentImportItem.preview">
              <div class="wizard-toolbar">
                <div class="wizard-field wizard-field-file">
                  <span class="wizard-label">文件</span>
                  <span class="wizard-file-title" :title="currentImportItem.file.name">
                    {{ currentImportItem.file.name }}
                  </span>
                </div>
                <div v-if="currentImportItem.preview.sheets.length > 1" class="wizard-field">
                  <span class="wizard-label">工作表</span>
                  <el-select
                    v-model="currentImportItem.sheet"
                    size="small"
                    class="wizard-sheet-select"
                    @change="onWizardSheetChange"
                  >
                    <el-option
                      v-for="sheet in currentImportItem.preview.sheets"
                      :key="sheet.name"
                      :label="sheet.name"
                      :value="sheet.name"
                    />
                  </el-select>
                </div>
                <div class="wizard-field">
                  <span class="wizard-label">表头行</span>
                  <el-select
                    v-model="currentImportItem.headerRow"
                    size="small"
                    class="wizard-header-select"
                    @change="onWizardHeaderRowChange"
                  >
                    <el-option
                      v-for="opt in headerRowOptions"
                      :key="opt.value"
                      :label="opt.label"
                      :value="opt.value"
                    />
                  </el-select>
                </div>
              </div>

              <div class="wizard-summary">
                <span
                  v-if="currentImportItem.preview.platform_detect"
                  class="wizard-platform"
                  :class="{ detected: currentImportItem.preview.platform_detect.template_id }"
                  :title="currentImportItem.preview.platform_detect.hint"
                >
                  {{ currentImportItem.preview.platform_detect.template_id ? '已识别' : '未识别' }}：
                  {{ currentImportItem.preview.platform_detect.label }}
                  · 列名词典命中
                  {{ currentImportItem.preview.platform_detect.alias_hits }}/{{
                    currentImportItem.preview.platform_detect.alias_total
                  }}
                </span>
                <span>数据行 <strong>{{ currentImportItem.preview.data_rows }}</strong> 行</span>
                <span v-if="currentImportItem.preview.total_rows" class="wizard-total">
                  检测到 {{ currentImportItem.preview.total_rows }} 行合计/汇总行
                  <el-checkbox v-model="currentImportItem.skipTotals" size="small">
                    导入时跳过
                  </el-checkbox>
                </span>
                <span v-if="currentImportItem.preview.date_column">
                  日期列：<code>{{ currentImportItem.preview.date_column }}</code>
                </span>
              </div>
              <div v-if="currentImportItem.preview.quality" class="wizard-quality">
                <span class="wizard-quality-title">数据质量自检</span>
                <template v-if="qualityChips(currentImportItem.preview.quality).length">
                  <span
                    v-for="(chip, qIndex) in qualityChips(currentImportItem.preview.quality)"
                    :key="qIndex"
                    class="wizard-quality-chip"
                    :class="{ 'is-warn': chip.warn }"
                  >
                    {{ chip.text }}
                  </span>
                </template>
                <span v-else class="wizard-quality-chip is-ok">未发现重复行、异常日期或非数值</span>
                <span
                  v-if="currentImportItem.preview.overlap && currentImportItem.preview.overlap.rows > 0"
                  class="wizard-quality-chip is-warn"
                >
                  将覆盖 {{ currentImportItem.preview.overlap.table_name }} 已有
                  {{ currentImportItem.preview.overlap.rows }} 行旧数据（可在导入记录撤销）
                </span>
              </div>
              <el-alert
                v-for="(warning, wIndex) in currentImportItem.preview.warnings"
                :key="wIndex"
                :title="warning"
                type="warning"
                :closable="false"
                show-icon
                class="wizard-warn"
              />

              <div class="wizard-section-title">
                列映射
                <span class="muted">把原始列名对应到语义字段，未识别的列可直接下拉选择或输入</span>
              </div>
              <div class="wizard-map">
                <div class="wizard-map-row wizard-map-head">
                  <span>原始列名</span>
                  <span>目标字段</span>
                  <span>识别</span>
                </div>
                <div
                  v-for="row in currentImportItem.mapping"
                  :key="row.original"
                  class="wizard-map-row"
                >
                  <span class="wizard-map-original" :title="row.original">{{ row.original }}</span>
                  <el-select
                    v-model="row.name"
                    size="small"
                    filterable
                    allow-create
                    default-first-option
                    class="wizard-map-select"
                    @change="row.hit = 'custom'"
                  >
                    <el-option
                      v-for="opt in FIELD_OPTIONS"
                      :key="opt.value"
                      :label="`${opt.label}（${opt.value}）`"
                      :value="opt.value"
                    />
                  </el-select>
                  <el-tag size="small" :type="hitTagType(row.hit)" effect="plain">
                    {{ hitLabel(row.hit) }}
                  </el-tag>
                </div>
              </div>
              <p v-if="currentMappingErrors.length" class="wizard-map-error" role="alert">
                {{ currentMappingErrors[0] }}
              </p>

              <div class="wizard-section-title">
                数据预览
                <span class="muted">前 {{ currentImportItem.preview.sample_rows.length }} 行</span>
              </div>
              <div class="wizard-sample">
                <table>
                  <thead>
                    <tr>
                      <th v-for="(col, cIndex) in currentImportItem.preview.columns" :key="cIndex">
                        {{ col }}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="(row, rIndex) in currentImportItem.preview.sample_rows"
                      :key="rIndex"
                    >
                      <td v-for="(cell, cIndex) in row" :key="cIndex">
                        {{ cell === null || cell === undefined ? '' : cell }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>

              <div
                v-if="currentImportItem.status === 'done' && currentImportItem.result"
                class="callout wizard-result"
              >
                <strong>
                  已导入到 {{ currentImportItem.result.table_name }}：本次
                  {{ currentImportItem.result.imported_rows }} 行<template
                    v-if="currentImportItem.result.replaced_rows"
                  >，替换旧数据 {{ currentImportItem.result.replaced_rows }} 行</template>
                </strong>
              </div>
            </template>
          </template>
        </div>
        <template #footer>
          <div class="wizard-footer">
            <span class="muted wizard-progress">
              <template v-if="importQueue.length > 1">
                已完成 {{ queueDoneCount }} / {{ importQueue.length }} 个文件
              </template>
            </span>
            <div class="wizard-footer-actions">
              <el-button :disabled="importing" @click="wizardVisible = false">关闭</el-button>
              <el-button
                v-if="currentImportItem && currentImportItem.status !== 'done' && nextPendingIndex >= 0"
                :disabled="importing"
                @click="skipWizardFile"
              >
                跳过此文件
              </el-button>
              <el-button
                type="primary"
                :loading="currentImportItem?.status === 'importing'"
                :disabled="wizardPrimaryDisabled"
                @click="onWizardPrimary"
              >
                {{ wizardPrimaryLabel }}
              </el-button>
            </div>
          </div>
        </template>
      </el-dialog>

      <el-dialog
        v-model="metricRuleDialogVisible"
        :title="metricRuleEditingId ? '编辑巡检规则' : '添加巡检规则'"
        width="580px"
        append-to-body
      >
        <el-form label-position="top" class="metric-rule-form">
          <el-form-item label="规则名称（可选，留空自动生成）">
            <el-input v-model="metricRuleDraft.name" maxlength="80" placeholder="如：线索成本连续超标" />
          </el-form-item>
          <div class="form-grid">
            <el-form-item label="监控指标">
              <el-select
                v-model="metricRuleDraft.metric"
                class="full-width"
                @change="onMetricRuleMetricChange"
              >
                <el-option
                  v-for="item in metricAlerts?.metrics || []"
                  :key="item.value"
                  :label="`${item.label}（${item.value}）`"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="触发条件（阈值）">
              <div class="metric-rule-condition">
                <el-select v-model="metricRuleDraft.op" class="metric-rule-op">
                  <el-option
                    v-for="item in metricAlerts?.ops || []"
                    :key="item.value"
                    :label="item.label"
                    :value="item.value"
                  />
                </el-select>
                <el-input-number
                  v-model="metricRuleDraft.threshold"
                  :min="0"
                  :step="1"
                  :precision="4"
                  controls-position="right"
                  class="metric-rule-threshold"
                />
              </div>
            </el-form-item>
          </div>
          <p class="field-hint">
            <span>点击率 / 转化率请填小数（0.015 表示 1.5%）；阈值单位与指标一致（元 / % / 条）。</span>
          </p>
          <div class="form-grid">
            <el-form-item label="连续超标天数">
              <el-input-number
                v-model="metricRuleDraft.consecutive_days"
                :min="1"
                :max="14"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
            <el-form-item label="监控范围">
              <el-select
                v-model="metricRuleDraft.scope_type"
                class="full-width"
                @change="onMetricRuleScopeChange"
              >
                <el-option
                  v-for="item in metricAlerts?.scopes || []"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
          </div>
          <el-form-item v-if="metricRuleDraft.scope_type === 'channel'" label="渠道">
            <el-select
              v-model="metricRuleDraft.scope_value"
              class="full-width"
              filterable
              allow-create
              default-first-option
              placeholder="选择渠道"
            >
              <el-option
                v-for="item in metricAlerts?.channels || []"
                :key="item.value"
                :label="`${item.label}（${item.value}）`"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item
            v-else-if="metricRuleDraft.scope_type === 'plan'"
            label="计划名称（需与 ad_plan.plan_name 完全一致）"
          >
            <el-input v-model="metricRuleDraft.scope_value" maxlength="128" placeholder="如：抖音-计划3" />
          </el-form-item>
          <el-form-item label="启用状态">
            <el-switch v-model="metricRuleDraft.enabled" active-text="启用" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="metricRuleDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="metricRuleSaving" @click="saveMetricRule">
            {{ metricRuleEditingId ? '保存' : '添加' }}
          </el-button>
        </template>
      </el-dialog>

      <section class="settings-card demo-card">
        <div class="settings-card-head">
          <h2>模拟数据</h2>
          <span class="muted">一键重建 90 天演示数据（固定种子可复现，埋 5 类可验证异常）</span>
        </div>
        <div class="demo-controls">
          <el-button type="primary" plain :loading="demoGenerating" @click="runDemoGenerate">
            {{ demoGenerating ? '生成中…' : '立即生成' }}
          </el-button>
          <div class="demo-auto">
            <el-switch
              :model-value="demoAuto"
              :loading="demoSwitching"
              @change="toggleDemoAuto"
            />
            <span class="muted">每天 {{ demoTask?.time || '05:00' }} 自动生成</span>
          </div>
        </div>
        <div v-if="demoTask" class="field-hint demo-task-note">
          <span>
            定时任务「{{ demoTask.name }}」{{ demoTask.enabled ? '已启用' : '已停用' }}
            <template v-if="demoTask.enabled && demoTask.next_run_at">
              ，下次运行 {{ demoTask.next_run_at.replace('T', ' ') }}
            </template>
            <template v-if="demoTask.last_run_at">
              ，上次 {{ demoTask.last_run_at.replace('T', ' ') }}（{{ demoTask.last_status === 'success' ? '成功' : demoTask.last_status || '—' }}）
            </template>
            ，可在「定时任务」页管理
          </span>
        </div>
        <div v-if="demoResult" class="callout demo-result">
          <strong>
            已生成：{{ demoResult.plans }} 计划 / {{ demoResult.creatives }} 创意 /
            {{ demoResult.stats }} 行日统计（{{ demoResult.date_start }} ~ {{ demoResult.date_end }}）
          </strong>
          <p class="muted">已埋异常：{{ demoResult.anomalies }}；仅重建核心表，导入的 imp_* 表不受影响</p>
        </div>
      </section>

      <section class="settings-card mcp-card">
        <div class="settings-card-head">
          <h2>MCP 外部工具</h2>
          <span class="muted">域外问题自动路由：命中工具时调用飞书等外部服务取数</span>
          <el-button
            class="mcp-add-btn"
            size="small"
            type="primary"
            plain
            :icon="Plus"
            :disabled="batchTesting"
            @click="openAddMcp"
          >
            添加服务
          </el-button>
        </div>

        <div v-loading="mcpLoading" class="mcp-list">
          <div v-for="(server, index) in mcpServers" :key="server.name" class="mcp-row">
            <div class="mcp-main">
              <div class="mcp-name-line">
                <span class="mcp-name">{{ server.name }}</span>
                <el-tag size="small" effect="plain" round>
                  {{ server.transport === 'stdio' ? '本地进程' : '远程 HTTP' }}
                </el-tag>
                <el-tag
                  size="small"
                  :type="server.enabled ? 'success' : 'info'"
                  effect="light"
                >
                  {{ server.enabled ? '启用中' : '已停用' }}
                </el-tag>
                <span
                  v-if="mcpTestStatuses[server.name]"
                  class="mcp-status"
                  :class="mcpTestStatuses[server.name].ok ? 'ok' : 'bad'"
                >
                  {{
                    mcpTestStatuses[server.name].ok
                      ? `测试通过 · ${mcpTestStatuses[server.name].latency_ms} ms`
                      : '测试失败'
                  }}
                </span>
              </div>
              <p class="mcp-desc" :title="server.transport === 'stdio' ? `${server.command} ${server.args.join(' ')}` : server.url">
                {{ server.transport === 'stdio' ? `${server.command} ${server.args.join(' ')}` : server.url }}
              </p>
            </div>
            <div class="mcp-actions">
              <el-button
                size="small"
                :loading="mcpTestingName === server.name"
                :disabled="batchTesting"
                @click="runMcpTest(index)"
              >
                <el-icon><Connection /></el-icon>测试
              </el-button>
              <el-button size="small" :disabled="batchTesting" @click="toggleMcp(index)">
                {{ server.enabled ? '停用' : '启用' }}
              </el-button>
              <el-button
                size="small"
                :icon="EditPen"
                :disabled="batchTesting"
                @click="openEditMcp(index)"
              />
              <el-button
                size="small"
                :icon="Delete"
                type="danger"
                plain
                :disabled="batchTesting"
                @click="removeMcp(index)"
              />
            </div>
          </div>
          <p v-if="!mcpServers.length && !mcpLoading" class="muted mcp-empty">
            暂无 MCP 服务，添加后可调用外部工具取数。
          </p>
        </div>

        <div v-if="mcpTestResult" class="mcp-test-result" :class="mcpTestResult.result.ok ? 'ok' : 'bad'">
          <template v-if="mcpTestResult.result.ok">
            <strong>「{{ mcpTestResult.name }}」连接成功 · {{ mcpTestResult.result.latency_ms }} ms · {{ mcpTestResult.result.tools.length }} 个工具</strong>
            <ul class="mcp-tool-list">
              <li v-for="tool in mcpTestResult.result.tools" :key="tool.name">
                <code>{{ tool.name }}</code>
                <span class="muted">{{ tool.description || '（无描述）' }}</span>
              </li>
            </ul>
          </template>
          <template v-else>
            <strong>「{{ mcpTestResult.name }}」连接失败</strong>
            <p class="muted">{{ mcpTestResult.result.error }}</p>
          </template>
        </div>
      </section>
    </div>

    <el-dialog
      v-model="mcpEditorVisible"
      :title="mcpEditingIndex >= 0 ? '编辑 MCP 服务' : '添加 MCP 服务'"
      width="620px"
      append-to-body
    >
      <el-form label-position="top" class="mcp-editor">
        <el-form-item>
          <div class="mcp-templates">
            <span class="muted">快速模板：</span>
            <el-button size="small" @click="fillFeishuTemplate">飞书（官方 lark-mcp）</el-button>
            <el-button size="small" @click="mcpJsonOpen = !mcpJsonOpen">粘贴 mcp.json</el-button>
          </div>
          <div v-if="mcpJsonOpen" class="mcp-json-import">
            <el-input
              v-model="mcpJsonText"
              type="textarea"
              :rows="5"
              placeholder='{"mcpServers":{"feishu":{"command":"npx","args":["-y","@larksuiteoapi/lark-mcp"],"env":{"APP_ID":"..."}}}}'
            />
            <div class="mcp-json-actions">
              <el-button size="small" type="primary" @click="applyMcpJson">解析填充</el-button>
              <el-button size="small" @click="mcpJsonOpen = false">取消</el-button>
            </div>
          </div>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="服务名称">
            <el-input v-model="mcpDraft.name" maxlength="64" placeholder="如 feishu" />
          </el-form-item>
          <el-form-item label="连接方式">
            <el-select v-model="mcpDraft.transport" class="full-width">
              <el-option label="stdio（本地命令）" value="stdio" />
              <el-option label="HTTP（远程端点）" value="http" />
            </el-select>
          </el-form-item>
        </div>

        <template v-if="mcpDraft.transport === 'stdio'">
          <el-form-item label="启动命令">
            <el-input v-model="mcpDraft.command" placeholder="如 npx 或 python 的绝对路径" />
          </el-form-item>
          <el-form-item label="命令参数（每行一个）">
            <el-input
              v-model="mcpArgsText"
              type="textarea"
              :rows="4"
              placeholder="-y&#10;@larksuiteoapi/lark-mcp&#10;mcp&#10;-a <App ID>&#10;-s <App Secret>"
            />
          </el-form-item>
          <el-form-item label="环境变量（KEY=VALUE，每行一个；密钥保存后只显示掩码，不改则沿用）">
            <el-input v-model="mcpEnvText" type="textarea" :rows="2" placeholder="APP_SECRET=xxx" />
          </el-form-item>
        </template>

        <template v-else>
          <el-form-item label="服务地址">
            <el-input v-model="mcpDraft.url" placeholder="https://example.com/mcp" />
          </el-form-item>
          <el-form-item label="请求头（KEY=VALUE，每行一个；令牌保存后只显示掩码，不改则沿用）">
            <el-input v-model="mcpHeadersText" type="textarea" :rows="2" placeholder="Authorization=Bearer xxx" />
          </el-form-item>
        </template>

        <div class="form-grid">
          <el-form-item label="调用超时（秒）">
            <el-input-number
              v-model="mcpDraft.timeout_sec"
              :min="5"
              :max="120"
              controls-position="right"
              class="full-width"
            />
          </el-form-item>
          <el-form-item label="启用状态">
            <el-switch v-model="mcpDraft.enabled" active-text="启用" />
          </el-form-item>
        </div>

        <el-form-item label="允许的工具（每行一个名称；留空表示全部允许）">
          <el-input v-model="mcpAllowedText" type="textarea" :rows="2" placeholder="留空允许全部" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="mcpEditorVisible = false">取消</el-button>
        <el-button type="primary" :loading="mcpSaving" @click="saveMcp">
          {{ mcpEditingIndex >= 0 ? '保存' : '添加' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.wizard-platform {
  font-size: 12px;
  border-radius: 999px;
  padding: 2px 10px;
  border: 1px solid var(--border);
  color: var(--muted);
  cursor: help;
}

.wizard-platform.detected {
  color: var(--success);
  border-color: color-mix(in srgb, var(--success) 40%, transparent);
}
</style>
