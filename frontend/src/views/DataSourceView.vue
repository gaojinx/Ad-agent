<script setup lang="ts">
import { computed, nextTick, onMounted, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { CircleCheck, Delete, EditPen, Plus, Refresh, RefreshLeft, Upload, View, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import McpPanel from '@/components/admin/McpPanel.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import { handleSettingsAuthError as handleAuthError } from '@/utils/settingsAuth'

import {
  checkDataQuality,
  cleanupAttachmentTables,
  createBilibiliAuthorizeUrl,
  createMetricAlert,
  createTask,
  deleteImportedTable,
  deleteMetricAlert,
  exchangeBilibiliCode,
  generateDemoData,
  getBilibiliAccounts,
  getDataQuality,
  getImportHistory,
  getImportedTables,
  getMetricAlerts,
  getSettings,
  getTasks,
  importData,
  previewImportFile,
  previewImportedTable,
  refreshBilibiliToken,
  runMetricAlerts,
  setTaskMode,
  testDbConnection,
  undoImportBatch,
  updateMetricAlert,
  updateSettings,
  updateTask,
} from '@/api'
import type { BilibiliAccountsResult } from '@/api/bilibili'
import { ApiError } from '@/api/http'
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
  MetricAlertPayload,
  MetricAlertRule,
  MetricAlertsOverview,
  ScheduledTask,
  SettingsResponse,
  SettingsUpdate,
} from '@/api/types'

const settings = ref<SettingsResponse | null>(null)
const mcpPanelRef = ref<InstanceType<typeof McpPanel> | null>(null)
const route = useRoute()
const router = useRouter()
/** 数据源页按业务域拆分为子页签（M09）：连接配置 / 数据接入 / 巡检与告警 / MCP 服务 */
type DataSourceSection = 'connect' | 'ingest' | 'alerts' | 'mcp'
const DATA_SOURCE_SECTIONS: Array<{ key: DataSourceSection; label: string; hint: string }> = [
  { key: 'connect', label: '连接配置', hint: '数据库连接、查询约束、巨量引擎 / 哔哩哔哩 API' },
  { key: 'ingest', label: '数据接入', hint: '导入真实数据、模拟数据' },
  { key: 'alerts', label: '巡检与告警', hint: '数据健康、指标异常巡检' },
  { key: 'mcp', label: 'MCP 服务', hint: '内置工具目录、外部工具连接与测试' },
]
const activeSection = computed<DataSourceSection>(() => {
  const wanted = typeof route.query.section === 'string' ? route.query.section : ''
  return DATA_SOURCE_SECTIONS.some((item) => item.key === wanted)
    ? (wanted as DataSourceSection)
    : 'connect'
})
function selectSection(key: DataSourceSection): void {
  void router.replace({ path: route.path, query: { ...route.query, section: key } })
}

const dsTabsEl = ref<HTMLElement | null>(null)
const {
  indicator: dsTabIndicator,
  pulse: dsTabPulse,
  measure: measureDsTabs,
  pulseIndicator: pulseDsTab,
  observe: observeDsTabs,
} = useCapsuleIndicator(dsTabsEl, '.ds-section-tab.active')

watch(activeSection, async () => {
  await nextTick()
  measureDsTabs()
  pulseDsTab()
})

onMounted(() => {
  observeDsTabs()
  measureDsTabs()
})

const loading = ref(false)
const saving = ref(false)
const testingDb = ref(false)
const batchTesting = ref(false)
const mcpTestingName = ref('')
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
  bilibili_base_url: 'https://cm.bilibili.com',
  bilibili_client_id: '',
  bilibili_client_secret: '',
  bilibili_redirect_uri: '',
  bilibili_account_ids: '',
  bilibili_subject_type: '',
  bilibili_subject_id: '',
  bilibili_scope: '',
  bilibili_timeout_sec: 30,
  bilibili_access_token: '',
  bilibili_refresh_token: '',
})
const oeTokenClear = ref(false)
const bilibiliSecretClear = ref(false)
const bilibiliAccessTokenClear = ref(false)
const bilibiliRefreshTokenClear = ref(false)
const showBilibiliTokenInputs = ref(false)
const bilibiliBusy = ref<'' | 'url' | 'exchange' | 'refresh' | 'accounts' | 'clear'>('')
const bilibiliAuthorizeUrl = ref('')
const bilibiliCodeInput = ref('')
const bilibiliAccounts = ref<BilibiliAccountsResult | null>(null)
const bilibiliAccountsError = ref('')

const bilibiliAppConfigured = computed(() => {
  const data = settings.value
  return Boolean(
    data?.bilibili_client_id && data?.bilibili_client_secret_configured && data?.bilibili_redirect_uri,
  )
})
const bilibiliAuthorized = computed(() => {
  const data = settings.value
  return Boolean(data?.bilibili_access_token_configured || data?.bilibili_refresh_token_configured)
})
const bilibiliStatusText = computed(() => {
  if (!bilibiliAppConfigured.value) return '未配置完整'
  if (!bilibiliAuthorized.value) return '待授权'
  return '已授权'
})
const bilibiliMissingFields = computed(() => {
  const missing: string[] = []
  if (!form.bilibili_client_id.trim()) missing.push('应用 ID')
  if (!form.bilibili_client_secret.trim() && !settings.value?.bilibili_client_secret_configured) {
    missing.push('应用密钥')
  }
  if (!form.bilibili_redirect_uri.trim()) missing.push('回调地址')
  return missing
})
const bilibiliAccountCount = computed(() => {
  const ids = form.bilibili_account_ids
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)
  return new Set(ids).size
})

function formatBilibiliTime(value?: string): string {
  if (!value) return '未记录'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function parseBilibiliAccountIds(raw: string): string[] {
  const seen = new Set<string>()
  const ids: string[] = []
  for (const token of raw.split(/[,，\s]+/)) {
    const value = token.trim()
    if (!value || seen.has(value)) continue
    seen.add(value)
    ids.push(value)
  }
  return ids
}

function isBilibiliAccountSelected(accountId: string | number): boolean {
  return parseBilibiliAccountIds(form.bilibili_account_ids).includes(String(accountId))
}

function toggleBilibiliAccount(accountId: string | number): void {
  const id = String(accountId)
  const current = parseBilibiliAccountIds(form.bilibili_account_ids)
  const next = current.includes(id) ? current.filter((item) => item !== id) : [...current, id]
  form.bilibili_account_ids = next.join(',')
}

function fillAllBilibiliAccounts(): void {
  const rows = bilibiliAccounts.value?.accounts || []
  form.bilibili_account_ids = parseBilibiliAccountIds(
    rows.map((item) => String(item.account_id)).join(','),
  ).join(',')
}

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
  form.bilibili_base_url = data.bilibili_base_url || 'https://cm.bilibili.com'
  form.bilibili_client_id = data.bilibili_client_id || ''
  form.bilibili_client_secret = ''
  form.bilibili_redirect_uri = data.bilibili_redirect_uri || ''
  form.bilibili_account_ids = data.bilibili_account_ids || ''
  form.bilibili_subject_type = data.bilibili_subject_type || ''
  form.bilibili_subject_id = data.bilibili_subject_id || ''
  form.bilibili_scope = data.bilibili_scope || ''
  form.bilibili_timeout_sec = data.bilibili_timeout_sec || 30
  form.bilibili_access_token = ''
  form.bilibili_refresh_token = ''
  oeTokenClear.value = false
  bilibiliSecretClear.value = false
  bilibiliAccessTokenClear.value = false
  bilibiliRefreshTokenClear.value = false
  showBilibiliTokenInputs.value = false
  bilibiliAuthorizeUrl.value = ''
  bilibiliCodeInput.value = ''
  bilibiliAccounts.value = null
  bilibiliAccountsError.value = ''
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
  const biliBase = form.bilibili_base_url.trim()
  if (biliBase && !/^https?:\/\//i.test(biliBase)) return '哔哩哔哩 MAPI 地址需以 http:// 或 https:// 开头'
  if (form.bilibili_timeout_sec < 5 || form.bilibili_timeout_sec > 120) {
    return '哔哩哔哩请求超时需在 5~120 秒之间'
  }
  const biliSubType = form.bilibili_subject_type.trim()
  const biliSubId = form.bilibili_subject_id.trim()
  if (Boolean(biliSubType) !== Boolean(biliSubId)) {
    return '哔哩哔哩主体类型与主体 ID 需成对填写'
  }
  if (biliSubId && !/^\d+$/.test(biliSubId)) return '哔哩哔哩主体 ID 需为数字'
  const biliAccountIds = parseBilibiliAccountIds(form.bilibili_account_ids)
  if (biliAccountIds.some((id) => !/^\d+$/.test(id))) {
    return '哔哩哔哩广告账户 ID 需为逗号分隔的数字'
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
    bilibili_base_url: form.bilibili_base_url.trim() || 'https://cm.bilibili.com',
    bilibili_client_id: form.bilibili_client_id.trim(),
    bilibili_redirect_uri: form.bilibili_redirect_uri.trim(),
    bilibili_account_ids: parseBilibiliAccountIds(form.bilibili_account_ids).join(','),
    bilibili_subject_type: form.bilibili_subject_type.trim(),
    bilibili_subject_id: form.bilibili_subject_id.trim(),
    bilibili_scope: form.bilibili_scope.trim(),
    bilibili_timeout_sec: form.bilibili_timeout_sec,
  }
  const bilibiliSecret = form.bilibili_client_secret.trim()
  if (bilibiliSecretClear.value) payload.bilibili_client_secret = '-'
  else if (bilibiliSecret) payload.bilibili_client_secret = bilibiliSecret
  const biliAccess = form.bilibili_access_token.trim()
  if (bilibiliAccessTokenClear.value) payload.bilibili_access_token = '-'
  else if (biliAccess) payload.bilibili_access_token = biliAccess
  const biliRefresh = form.bilibili_refresh_token.trim()
  if (bilibiliRefreshTokenClear.value) payload.bilibili_refresh_token = '-'
  else if (biliRefresh) payload.bilibili_refresh_token = biliRefresh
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

/* ---------- 哔哩哔哩 MAPI OAuth 授权与账户读取 ---------- */

async function ensureBilibiliSaved(showWarning = true): Promise<boolean> {
  if (!dirty.value) return true
  const message = validateForm()
  if (message) {
    if (showWarning) ElMessage.warning(message)
    return false
  }
  return save(true)
}

async function generateBilibiliAuthorizeUrl(): Promise<void> {
  if (bilibiliBusy.value) return
  if (!(await ensureBilibiliSaved())) return
  if (!form.bilibili_client_id.trim()) {
    ElMessage.warning('请先填写并保存哔哩哔哩 MAPI 应用 ID（client_id）')
    return
  }
  if (!form.bilibili_redirect_uri.trim()) {
    ElMessage.warning('请先填写并保存回调地址 redirect_uri')
    return
  }
  bilibiliBusy.value = 'url'
  try {
    const result = await createBilibiliAuthorizeUrl({
      redirect_uri: form.bilibili_redirect_uri.trim(),
      scope: form.bilibili_scope.trim(),
    })
    bilibiliAuthorizeUrl.value = result.authorize_url
    ElMessage.success('授权链接已生成，请打开链接完成授权')
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : '生成授权链接失败，请稍后重试')
  } finally {
    bilibiliBusy.value = ''
  }
}

async function copyBilibiliAuthorizeUrl(): Promise<void> {
  if (!bilibiliAuthorizeUrl.value) return
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(bilibiliAuthorizeUrl.value)
    ElMessage.success('授权链接已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中链接复制')
  }
}

function openBilibiliAuthorizeUrl(): void {
  if (!bilibiliAuthorizeUrl.value) return
  window.open(bilibiliAuthorizeUrl.value, '_blank', 'noopener,noreferrer')
}

async function submitBilibiliCode(): Promise<void> {
  if (bilibiliBusy.value) return
  const raw = bilibiliCodeInput.value.trim()
  if (!raw) {
    ElMessage.warning('请粘贴授权码或授权后的完整回调地址')
    return
  }
  if (!(await ensureBilibiliSaved())) return
  bilibiliBusy.value = 'exchange'
  let authorized = false
  try {
    const result = await exchangeBilibiliCode(raw)
    applySettings(await getSettings())
    ElMessage.success(result.message || '授权成功，访问令牌与刷新令牌已保存')
    authorized = true
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : '换取令牌失败，请检查授权码后重试')
  } finally {
    bilibiliBusy.value = ''
  }
  if (authorized) await loadBilibiliAccounts(true)
}

async function refreshBilibiliAuthorization(): Promise<void> {
  if (bilibiliBusy.value) return
  if (!(await ensureBilibiliSaved())) return
  bilibiliBusy.value = 'refresh'
  try {
    const result = await refreshBilibiliToken()
    applySettings(await getSettings())
    ElMessage.success(result.message || '访问令牌已刷新')
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : '刷新令牌失败，请重新授权')
  } finally {
    bilibiliBusy.value = ''
  }
}

async function loadBilibiliAccounts(silent = false): Promise<void> {
  if (bilibiliBusy.value) return
  if (!(await ensureBilibiliSaved())) return
  bilibiliBusy.value = 'accounts'
  bilibiliAccountsError.value = ''
  try {
    const result = await getBilibiliAccounts()
    bilibiliAccounts.value = result
    if (!result.accounts.length) {
      const message = '当前授权范围内没有可用广告账户，请在 B站授权页勾选要授权的账户后重新授权'
      bilibiliAccountsError.value = message
      if (!silent) ElMessage.warning(message)
    } else if (!silent) {
      ElMessage.success(`已读取 ${result.accounts.length} 个授权广告账户`)
    }
  } catch (error) {
    const message = error instanceof ApiError ? error.message : '读取授权账户失败，请稍后重试'
    bilibiliAccountsError.value = message
    if (!silent) ElMessage.error(message)
  } finally {
    bilibiliBusy.value = ''
  }
}

async function clearBilibiliAuthorization(): Promise<void> {
  if (bilibiliBusy.value) return
  try {
    await ElMessageBox.confirm(
      '清除后需重新生成授权链接完成授权，确定清除已保存的 B站访问令牌与刷新令牌？',
      '清除 B站授权',
      { type: 'warning', confirmButtonText: '清除授权', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  if (!(await ensureBilibiliSaved())) return
  bilibiliBusy.value = 'clear'
  try {
    applySettings(
      await updateSettings({ bilibili_access_token: '-', bilibili_refresh_token: '-' }),
    )
    ElMessage.success('B站授权令牌已清除')
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : '清除授权失败，请稍后重试')
  } finally {
    bilibiliBusy.value = ''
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


async function ensureSavedForMcp(): Promise<boolean> {
  return save(true)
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
            @click="mcpPanelRef?.runAllTests()"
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

      <div ref="dsTabsEl" class="mode-capsule ds-section-tabs" role="tablist" aria-label="数据源配置分组">
        <span
          class="mode-indicator"
          :class="{ ready: dsTabIndicator.ready, moving: dsTabPulse }"
          aria-hidden="true"
          :style="{
            width: `${dsTabIndicator.width}px`,
            height: `${dsTabIndicator.height}px`,
            transform: `translate(${dsTabIndicator.left}px, ${dsTabIndicator.top}px)`,
          }"
        ></span>
        <button
          v-for="item in DATA_SOURCE_SECTIONS"
          :key="item.key"
          type="button"
          class="mode-btn ds-section-tab"
          :class="{ active: activeSection === item.key }"
          role="tab"
          :aria-selected="activeSection === item.key"
          :title="item.hint"
          @click="selectSection(item.key)"
        >
          <span class="mode-btn-label">{{ item.label }}</span>
        </button>
      </div>

      <el-form v-show="activeSection === 'connect'" label-position="top" class="settings-form">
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

      <section v-show="activeSection === 'connect'" class="settings-card oceanengine-card">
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

      <section v-show="activeSection === 'connect'" class="settings-card bilibili-card">
        <div class="settings-card-head bilibili-head">
          <div class="bilibili-head-main">
            <span class="bilibili-mark" aria-hidden="true">B</span>
            <div class="bilibili-head-text">
              <div class="bilibili-title-line">
                <h2>哔哩哔哩 MAPI</h2>
                <el-tag size="small" :type="bilibiliAuthorized ? 'success' : 'warning'" effect="light">
                  {{ bilibiliStatusText }}
                </el-tag>
              </div>
              <div class="field-hint bilibili-intro">
                <span>
                  接入 B站商业化广告数据：填写应用凭据 → 完成 OAuth 授权 → 选择同步账户。还没有应用凭据？前往
                  <a
                    class="bilibili-doc-link"
                    href="https://ad.bilibili.com/developer/onboard"
                    target="_blank"
                    rel="noopener noreferrer"
                  >B站商业化开发者中心</a>
                  注册并创建应用。
                </span>
              </div>
            </div>
          </div>
        </div>

        <div class="bilibili-progress" role="list" aria-label="哔哩哔哩 MAPI 接入进度">
          <div
            class="bilibili-progress-step"
            :class="bilibiliMissingFields.length ? 'is-todo' : 'is-done'"
            role="listitem"
          >
            <span class="bilibili-step-badge">{{ bilibiliMissingFields.length ? '1' : '✓' }}</span>
            <div class="bilibili-step-text">
              <div class="bilibili-step-title">填写应用凭据</div>
              <div class="bilibili-step-desc">
                {{
                  bilibiliMissingFields.length
                    ? `待填写：${bilibiliMissingFields.join('、')}`
                    : '应用凭据已填写完整'
                }}
              </div>
            </div>
          </div>
          <div
            class="bilibili-progress-step"
            :class="bilibiliAuthorized ? 'is-done' : bilibiliMissingFields.length ? '' : 'is-active'"
            role="listitem"
          >
            <span class="bilibili-step-badge">{{ bilibiliAuthorized ? '✓' : '2' }}</span>
            <div class="bilibili-step-text">
              <div class="bilibili-step-title">完成 OAuth 授权</div>
              <div class="bilibili-step-desc">
                {{ bilibiliAuthorized ? '授权令牌已保存' : '生成授权链接并换取令牌' }}
              </div>
            </div>
          </div>
          <div
            class="bilibili-progress-step"
            :class="bilibiliAccountCount ? 'is-done' : bilibiliAuthorized ? 'is-active' : ''"
            role="listitem"
          >
            <span class="bilibili-step-badge">{{ bilibiliAccountCount ? '✓' : '3' }}</span>
            <div class="bilibili-step-text">
              <div class="bilibili-step-title">选择同步账户</div>
              <div class="bilibili-step-desc">
                {{ bilibiliAccountCount ? `已指定 ${bilibiliAccountCount} 个账户` : '默认同步全部授权账户' }}
              </div>
            </div>
          </div>
        </div>

        <el-form label-position="top" :model="form" class="bilibili-form">
          <div class="settings-columns bilibili-columns">
            <div class="bilibili-config-col">
              <div class="bilibili-col-head">
                <span class="bilibili-col-title">应用配置</span>
                <span class="bilibili-col-note">回调地址需与开发者后台完全一致</span>
              </div>
            <el-form-item label="MAPI 地址">
              <el-input
                v-model="form.bilibili_base_url"
                placeholder="https://cm.bilibili.com"
                autocomplete="off"
              />
            </el-form-item>
            <div class="form-grid">
              <el-form-item label="应用 ID（Client ID）">
                <el-input
                  v-model="form.bilibili_client_id"
                  placeholder="B站开发者后台创建应用后获得"
                  maxlength="128"
                  autocomplete="off"
                />
              </el-form-item>
              <el-form-item label="应用密钥（Client Secret）">
                <el-input
                  v-model="form.bilibili_client_secret"
                  type="password"
                  show-password
                  name="bilibili-client-secret"
                  autocomplete="new-password"
                  :placeholder="
                    settings?.bilibili_client_secret_configured
                      ? `已保存：${settings.bilibili_client_secret_masked || '****'}（留空不修改）`
                      : 'B站开发者后台创建应用后获得'
                  "
                />
                <div v-if="bilibiliSecretClear" class="field-hint">
                  <span>保存后将清除已保存的应用密钥。</span>
                </div>
              </el-form-item>
            </div>
            <div v-if="settings?.bilibili_client_secret_configured" class="field-hint bilibili-secret-hint">
              <span>
                应用密钥仅保存在服务端并只回显掩码，留空保存不会覆盖。
                <el-button link type="primary" size="small" @click="bilibiliSecretClear = !bilibiliSecretClear">
                  {{ bilibiliSecretClear ? '取消清除' : '清除已保存密钥' }}
                </el-button>
              </span>
            </div>
            <el-form-item label="回调地址（redirect_uri）">
              <el-input
                v-model="form.bilibili_redirect_uri"
                placeholder="需与 B站开发者后台配置完全一致，例如 https://你的域名/callback"
                maxlength="500"
                autocomplete="off"
              />
              <div class="field-hint">
                <span>授权成功后浏览器会跳转到该地址；页面打不开也没关系，复制地址栏完整 URL 粘贴到右侧即可。</span>
              </div>
            </el-form-item>
            <div class="form-grid">
              <el-form-item label="权限范围（scope，可选）">
                <el-input
                  v-model="form.bilibili_scope"
                  placeholder="留空按应用后台配置，例如 1,3"
                  maxlength="512"
                  autocomplete="off"
                />
              </el-form-item>
              <el-form-item label="请求超时（秒）">
                <el-input-number
                  v-model="form.bilibili_timeout_sec"
                  :min="5"
                  :max="120"
                  controls-position="right"
                  class="full-width"
                />
              </el-form-item>
            </div>
            <div class="form-grid">
              <el-form-item label="主体类型（可选）">
                <el-select v-model="form.bilibili_subject_type" placeholder="自动读取授权主体" clearable>
                  <el-option label="自动（按授权范围）" value="" />
                  <el-option label="品牌银行组织（1）" value="1" />
                  <el-option label="代理商（3）" value="3" />
                </el-select>
              </el-form-item>
              <el-form-item label="主体 ID（可选）">
                <el-input
                  v-model="form.bilibili_subject_id"
                  placeholder="可与主体类型搭配过滤授权账户"
                  maxlength="64"
                  autocomplete="off"
                />
              </el-form-item>
            </div>
          </div>
          <div class="bilibili-auth-col">
            <div class="bilibili-auth-panel">
            <div class="bilibili-panel-head">
                <div>
                  <div class="bilibili-col-title">授权与令牌</div>
                  <div class="bilibili-col-note">访问令牌约 24 小时，刷新令牌 30 天</div>
                </div>
                <el-button
                  link
                  type="primary"
                  size="small"
                  @click="showBilibiliTokenInputs = !showBilibiliTokenInputs"
                >
                  {{ showBilibiliTokenInputs ? '收起手动填写' : '已有令牌？手动填写' }}
                </el-button>
              </div>

              <div class="bilibili-token-grid">
                <div
                  class="bilibili-token-card"
                  :class="{ configured: settings?.bilibili_access_token_configured }"
                >
                  <div class="bilibili-token-card-head">
                    <span>访问令牌</span>
                    <span class="bilibili-status-dot" aria-hidden="true"></span>
                  </div>
                  <div class="bilibili-token-value">
                    {{
                      settings?.bilibili_access_token_configured
                        ? settings.bilibili_access_token_masked || '已保存'
                        : '未配置'
                    }}
                  </div>
                  <div class="bilibili-token-meta">
                    到期：{{ formatBilibiliTime(settings?.bilibili_token_expires_at) }}
                  </div>
                </div>
                <div
                  class="bilibili-token-card"
                  :class="{ configured: settings?.bilibili_refresh_token_configured }"
                >
                  <div class="bilibili-token-card-head">
                    <span>刷新令牌</span>
                    <span class="bilibili-status-dot" aria-hidden="true"></span>
                  </div>
                  <div class="bilibili-token-value">
                    {{
                      settings?.bilibili_refresh_token_configured
                        ? settings.bilibili_refresh_token_masked || '已保存'
                        : '未配置'
                    }}
                  </div>
                  <div class="bilibili-token-meta">
                    到期：{{ formatBilibiliTime(settings?.bilibili_refresh_expires_at) }}
                  </div>
                </div>
              </div>

              <div v-if="showBilibiliTokenInputs" class="bilibili-manual-tokens">
                <div class="field-hint">
                  <span>完成 OAuth 授权后令牌会自动保存；仅在已持有令牌时需要手动填写。</span>
                </div>
                <div class="form-grid">
                  <div class="bilibili-manual-field">
                    <el-form-item label="访问令牌（Access Token）">
                      <el-input
                        v-model="form.bilibili_access_token"
                        type="password"
                        show-password
                        name="bilibili-access-token"
                        autocomplete="new-password"
                        :placeholder="
                          settings?.bilibili_access_token_configured
                            ? `已保存：${settings.bilibili_access_token_masked || '****'}（留空不修改）`
                            : '粘贴已有的访问令牌'
                        "
                      />
                    </el-form-item>
                    <div v-if="bilibiliAccessTokenClear" class="field-hint">
                      <span>
                        保存后将清除已保存令牌。
                        <el-button link type="primary" size="small" @click="bilibiliAccessTokenClear = false">
                          取消
                        </el-button>
                      </span>
                    </div>
                    <div v-else-if="settings?.bilibili_access_token_configured" class="field-hint">
                      <span>
                        留空保存不覆盖。
                        <el-button link type="primary" size="small" @click="bilibiliAccessTokenClear = true">
                          清除
                        </el-button>
                      </span>
                    </div>
                  </div>
                  <div class="bilibili-manual-field">
                    <el-form-item label="刷新令牌（Refresh Token）">
                      <el-input
                        v-model="form.bilibili_refresh_token"
                        type="password"
                        show-password
                        name="bilibili-refresh-token"
                        autocomplete="new-password"
                        :placeholder="
                          settings?.bilibili_refresh_token_configured
                            ? `已保存：${settings.bilibili_refresh_token_masked || '****'}（留空不修改）`
                            : '用于自动刷新访问令牌'
                        "
                      />
                    </el-form-item>
                    <div v-if="bilibiliRefreshTokenClear" class="field-hint">
                      <span>
                        保存后将清除已保存令牌。
                        <el-button link type="primary" size="small" @click="bilibiliRefreshTokenClear = false">
                          取消
                        </el-button>
                      </span>
                    </div>
                    <div v-else-if="settings?.bilibili_refresh_token_configured" class="field-hint">
                      <span>
                        留空保存不覆盖。
                        <el-button link type="primary" size="small" @click="bilibiliRefreshTokenClear = true">
                          清除
                        </el-button>
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              <div class="bilibili-auth-actions">
                <el-button
                  type="primary"
                  :loading="bilibiliBusy === 'url'"
                  :disabled="!!bilibiliBusy"
                  @click="generateBilibiliAuthorizeUrl"
                >
                  生成授权链接
                </el-button>
                <el-button
                  :loading="bilibiliBusy === 'refresh'"
                  :disabled="!!bilibiliBusy || !settings?.bilibili_refresh_token_configured"
                  @click="refreshBilibiliAuthorization"
                >
                  刷新令牌
                </el-button>
                <el-button
                  v-if="bilibiliAuthorized"
                  link
                  type="danger"
                  :loading="bilibiliBusy === 'clear'"
                  :disabled="!!bilibiliBusy"
                  @click="clearBilibiliAuthorization"
                >
                  清除授权
                </el-button>
              </div>

              <div v-if="bilibiliAuthorizeUrl" class="bilibili-auth-link">
                <div class="bilibili-auth-link-head">
                  <span class="bilibili-auth-link-title">授权链接已生成</span>
                  <span class="bilibili-inline-actions">
                    <el-button size="small" type="primary" plain @click="openBilibiliAuthorizeUrl">
                      打开授权页
                    </el-button>
                    <el-button size="small" @click="copyBilibiliAuthorizeUrl">复制链接</el-button>
                  </span>
                </div>
                <el-input
                  :model-value="bilibiliAuthorizeUrl"
                  type="textarea"
                  :rows="2"
                  resize="none"
                  readonly
                  class="bilibili-url-input"
                />
                <div class="field-hint">
                  <span>打开授权页并登录 B站账号完成授权，然后把浏览器地址栏的完整 URL（含 code）复制到下方。</span>
                </div>
              </div>

              <div class="bilibili-exchange">
                <div class="bilibili-exchange-head">
                  <span class="bilibili-exchange-title">粘贴授权结果</span>
                  <span class="bilibili-pill">10 分钟内有效 · 仅可使用一次</span>
                </div>
                <el-input
                  v-model="bilibiliCodeInput"
                  type="textarea"
                  :rows="3"
                  resize="none"
                  placeholder="粘贴授权后的完整回调 URL，或直接粘贴授权码 code"
                />
                <div class="bilibili-exchange-foot">
                  <span class="field-hint"><span>换取成功后自动读取授权范围内的广告账户</span></span>
                  <el-button
                    type="primary"
                    :loading="bilibiliBusy === 'exchange'"
                    :disabled="!!bilibiliBusy"
                    @click="submitBilibiliCode"
                  >
                    换取并保存令牌
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="bilibili-account-block">
          <div class="bilibili-account-head">
            <div class="bilibili-account-title-wrap">
              <div class="bilibili-account-title">同步广告账户</div>
              <div class="field-hint">
                <span>留空表示同步当前授权范围内的全部账户；也可手动填写或勾选下方读取到的账户 ID（多个用逗号分隔）。</span>
              </div>
            </div>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="bilibiliBusy === 'accounts'"
              :disabled="!!bilibiliBusy || !bilibiliAuthorized"
              @click="loadBilibiliAccounts()"
            >
              读取授权账户
            </el-button>
          </div>
          <el-form-item label="广告账户 ID">
            <el-input
              v-model="form.bilibili_account_ids"
              placeholder="逗号分隔，例如 123456,234567；留空同步全部授权账户"
            />
          </el-form-item>
          <div v-if="bilibiliAccountsError" class="bilibili-accounts-error" role="alert">
            {{ bilibiliAccountsError }}
          </div>
          <div v-if="bilibiliAccounts" class="bilibili-accounts-panel">
            <div class="bilibili-accounts-summary">
              <span>
                授权主体 {{ bilibiliAccounts.subjects.length }} 个 · 授权账户 {{ bilibiliAccounts.count }} 个
              </span>
              <span v-if="bilibiliAccounts.accounts.length">
                <el-button link type="primary" size="small" @click="fillAllBilibiliAccounts">
                  全部填入
                </el-button>
                <el-button link type="primary" size="small" @click="form.bilibili_account_ids = ''">
                  清空选择
                </el-button>
              </span>
            </div>
            <div v-if="bilibiliAccounts.subjects.length" class="bilibili-subjects">
              <el-tag
                v-for="subject in bilibiliAccounts.subjects"
                :key="`${subject.subject_type}-${subject.subject_id}`"
                size="small"
                type="info"
                effect="plain"
              >
                {{ subject.subject_name || `主体 ${subject.subject_id}` }}（{{
                  String(subject.subject_type) === '1' ? '品牌银行组织' : '代理商'
                }}）
              </el-tag>
            </div>
            <div v-if="bilibiliAccounts.accounts.length" class="bilibili-account-list">
              <button
                v-for="account in bilibiliAccounts.accounts"
                :key="String(account.account_id)"
                type="button"
                class="bilibili-account-item"
                :class="{ selected: isBilibiliAccountSelected(account.account_id) }"
                @click="toggleBilibiliAccount(account.account_id)"
              >
                <span class="bilibili-account-check">
                  {{ isBilibiliAccountSelected(account.account_id) ? '✓' : '+' }}
                </span>
                <span class="bilibili-account-name">
                  {{ account.account_name || `账户 ${account.account_id}` }}
                </span>
                <span class="bilibili-account-id">{{ account.account_id }}</span>
              </button>
            </div>
            <div class="field-hint">
              <span>勾选后请点击页面右上角「保存设置」；同步任务会按所选账户拉取每日投放报表。</span>
            </div>
          </div>
        </div>
        </el-form>
        <div class="field-hint bilibili-footnote">
          <span class="bilibili-footnote-dot" aria-hidden="true">i</span>
          <span>访问令牌有效期约 24 小时，同步时会自动用刷新令牌续期并回写；刷新令牌 30 天未刷新会过期，请定期同步或手动刷新。</span>
        </div>
      </section>

      <section v-show="activeSection === 'alerts'" class="settings-card data-health-card">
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

      <section v-show="activeSection === 'alerts'" class="settings-card metric-alert-card">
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

      <section v-show="activeSection === 'ingest'" class="settings-card import-card">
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

      <section v-show="activeSection === 'ingest'" class="settings-card demo-card">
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


      <McpPanel
        ref="mcpPanelRef"
        v-show="activeSection === 'mcp'"
        :active="activeSection === 'mcp'"
        :busy="saving || testingDb"
        :ensure-saved="ensureSavedForMcp"
        v-model:db-testing="testingDb"
        v-model:batch-testing="batchTesting"
        v-model:mcp-testing-name="mcpTestingName"
      />
    </div>


  </div>
</template>

<style scoped>
.ds-section-tabs {
  margin-bottom: 16px;
}

.ds-section-label {
  font-size: 13px;
  font-weight: 600;
}

.ds-section-hint {
  font-size: 11.5px;
  color: var(--muted);
}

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

.bilibili-card {
  margin-bottom: 16px;
}

.bilibili-head {
  align-items: flex-start;
  margin-bottom: 12px;
}

.bilibili-head-main {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.bilibili-mark {
  flex: 0 0 auto;
  width: 38px;
  height: 38px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 11px;
  font-size: 18px;
  font-weight: 800;
  line-height: 1;
  letter-spacing: -0.02em;
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 13%, transparent);
  border: 1px solid color-mix(in srgb, var(--el-color-primary) 26%, transparent);
}

.bilibili-head-text {
  min-width: 0;
}

.bilibili-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.bilibili-title-line h2 {
  margin: 0;
  font-size: 16px;
  line-height: 1.4;
}

.bilibili-intro {
  margin: 4px 0 0;
  line-height: 1.55;
}

.bilibili-doc-link {
  color: var(--el-color-primary);
  font-weight: 600;
  text-decoration: none;
}

.bilibili-doc-link:hover {
  text-decoration: underline;
}

.bilibili-progress {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin-bottom: 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--el-color-primary) 2.5%, transparent);
  overflow: hidden;
}

.bilibili-progress-step {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 11px 14px;
}

.bilibili-progress-step + .bilibili-progress-step {
  border-left: 1px solid var(--border);
}

.bilibili-step-badge {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 700;
  line-height: 1;
  color: var(--muted);
  background: color-mix(in srgb, var(--muted) 12%, transparent);
  border: 1px solid transparent;
  transition: color 0.18s ease, background 0.18s ease, border-color 0.18s ease;
}

.bilibili-progress-step.is-active .bilibili-step-badge {
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 14%, transparent);
  border-color: color-mix(in srgb, var(--el-color-primary) 35%, transparent);
}

.bilibili-progress-step.is-todo .bilibili-step-badge {
  color: var(--el-color-warning);
  background: color-mix(in srgb, var(--el-color-warning) 14%, transparent);
  border-color: color-mix(in srgb, var(--el-color-warning) 35%, transparent);
}

.bilibili-progress-step.is-done .bilibili-step-badge {
  color: var(--success);
  background: color-mix(in srgb, var(--success) 14%, transparent);
  border-color: color-mix(in srgb, var(--success) 32%, transparent);
}

.bilibili-step-text {
  display: grid;
  gap: 1px;
  min-width: 0;
}

.bilibili-step-title {
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.4;
}

.bilibili-step-desc {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--muted);
}

.bilibili-progress-step.is-todo .bilibili-step-desc {
  color: var(--el-color-warning);
}

.bilibili-form {
  margin: 0;
}

.bilibili-columns {
  margin-bottom: 0;
}

.bilibili-config-col,
.bilibili-auth-col {
  min-width: 0;
}

.bilibili-col-head,
.bilibili-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}

.bilibili-panel-head {
  align-items: flex-start;
}

.bilibili-col-title {
  font-size: 13px;
  font-weight: 700;
  line-height: 1.4;
}

.bilibili-col-note {
  margin-top: 2px;
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--muted);
}

.bilibili-form :deep(.el-form-item) {
  margin-bottom: 14px;
}

.bilibili-form :deep(.el-form-item__label) {
  margin-bottom: 6px;
  padding: 0;
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.45;
  color: var(--muted);
}

.bilibili-secret-hint {
  margin: -8px 0 12px;
}

.bilibili-auth-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--el-color-primary) 3%, transparent);
}

.bilibili-token-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.bilibili-token-card {
  display: grid;
  gap: 4px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-card, transparent);
}

.bilibili-token-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--muted);
}

.bilibili-status-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--muted) 45%, transparent);
}

.bilibili-token-card.configured .bilibili-status-dot {
  background: var(--success);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--success) 16%, transparent);
}

.bilibili-token-value {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.45;
  font-variant-numeric: tabular-nums;
}

.bilibili-token-card:not(.configured) .bilibili-token-value {
  font-weight: 500;
  color: var(--muted);
}

.bilibili-token-meta {
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--muted);
}

.bilibili-manual-tokens {
  padding: 10px 12px 0;
  border: 1px dashed color-mix(in srgb, var(--el-color-primary) 35%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, var(--el-color-primary) 3%, transparent);
}

.bilibili-manual-tokens > .field-hint {
  margin: 0 0 8px;
}

.bilibili-manual-field {
  min-width: 0;
}

.bilibili-manual-field > .field-hint {
  margin: -8px 0 10px;
  font-size: 11.5px;
}

.bilibili-auth-actions,
.bilibili-inline-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.bilibili-auth-link {
  display: grid;
  gap: 8px;
  padding: 12px;
  border: 1px solid color-mix(in srgb, var(--el-color-primary) 26%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, var(--el-color-primary) 5%, transparent);
}

.bilibili-auth-link-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.bilibili-auth-link-title {
  font-size: 12.5px;
  font-weight: 600;
}

.bilibili-url-input :deep(.el-textarea__inner) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}

.bilibili-exchange {
  display: grid;
  gap: 8px;
  padding-top: 4px;
}

.bilibili-exchange-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.bilibili-exchange-title {
  font-size: 12.5px;
  font-weight: 600;
}

.bilibili-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 1.5;
  white-space: nowrap;
  color: var(--muted);
  background: color-mix(in srgb, var(--muted) 10%, transparent);
}

.bilibili-exchange-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.bilibili-exchange-foot .field-hint {
  flex: 1 1 180px;
  margin-top: 0;
}

.bilibili-account-block {
  margin-top: 2px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--el-color-primary) 2%, transparent);
}

.bilibili-account-block :deep(.el-form-item) {
  margin-bottom: 0;
}

.bilibili-account-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.bilibili-account-title-wrap {
  min-width: 0;
}

.bilibili-account-title {
  font-size: 13px;
  font-weight: 700;
  margin-bottom: 2px;
}

.bilibili-accounts-error {
  margin: 10px 0 0;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12.5px;
  color: var(--el-color-danger);
  background: color-mix(in srgb, var(--el-color-danger) 8%, transparent);
}

.bilibili-accounts-panel {
  display: grid;
  gap: 10px;
  margin-top: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-card, transparent);
}

.bilibili-accounts-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
}

.bilibili-subjects {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.bilibili-account-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px;
  max-height: 240px;
  overflow-y: auto;
  padding-right: 2px;
}

.bilibili-account-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-card, transparent);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease, transform 0.16s ease;
}

.bilibili-account-item:hover {
  border-color: var(--el-color-primary);
}

.bilibili-account-item.selected {
  border-color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 10%, transparent);
}

.bilibili-account-check {
  flex: 0 0 auto;
  width: 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  font-size: 11px;
  font-weight: 700;
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 12%, transparent);
}

.bilibili-account-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
}

.bilibili-account-id {
  flex: 0 0 auto;
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.bilibili-footnote {
  align-items: flex-start;
  justify-content: flex-start;
  gap: 8px;
  margin-top: 12px;
  padding: 9px 12px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.55;
  background: color-mix(in srgb, var(--el-color-primary) 4%, transparent);
}

.bilibili-footnote-dot {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  margin-top: 1px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  font-size: 10px;
  font-weight: 700;
  font-style: normal;
  line-height: 1;
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 14%, transparent);
}

@media (max-width: 720px) {
  .bilibili-progress {
    grid-template-columns: 1fr;
  }

  .bilibili-progress-step + .bilibili-progress-step {
    border-left: none;
    border-top: 1px solid var(--border);
  }

  .bilibili-token-grid {
    grid-template-columns: 1fr;
  }

  .bilibili-progress-step {
    padding: 10px 12px;
  }

  .bilibili-account-head {
    flex-direction: column;
    align-items: stretch;
  }

  .bilibili-exchange-foot {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
