<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'

import { Connection, Delete, EditPen, Plus, Upload, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  deleteImportedTable,
  getImportedTables,
  getMcpServers,
  getSettings,
  importData,
  previewImportedTable,
  testDbConnection,
  testMcpServer,
  updateMcpServers,
  updateSettings,
} from '@/api'
import { ApiError, setSettingsToken } from '@/api/http'
import type {
  DbTestResult,
  ImportPreview,
  ImportResult,
  ImportedTableItem,
  McpServerProfile,
  McpTestResult,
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
})

const baseline = ref('')

function formSnapshot(): string {
  return JSON.stringify(form)
}

const dirty = computed(
  () => !!settings.value && baseline.value !== '' && formSnapshot() !== baseline.value,
)

function applySettings(data: SettingsResponse): void {
  settings.value = data
  form.sql_timeout_sec = data.sql_timeout_sec
  form.sql_max_rows = data.sql_max_rows
  form.mysql_host = data.mysql_host
  form.mysql_port = data.mysql_port
  form.mysql_db = data.mysql_db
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

/** 后端开启 SETTINGS_TOKEN 鉴权且令牌无效时，弹窗收集令牌并允许重试一次。 */
async function handleAuthError(error: unknown): Promise<boolean> {
  if (!(error instanceof ApiError) || error.status !== 401) return false
  try {
    const { value } = await ElMessageBox.prompt(
      '后端已开启设置访问鉴权（SETTINGS_TOKEN），请输入访问令牌后重试。',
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
  }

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

onBeforeRouteLeave(async () => {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm(
      '当前有未保存的数据源配置，离开后修改会丢失。确定离开吗？',
      '有未保存的修改',
      { confirmButtonText: '离开', cancelButtonText: '继续编辑', type: 'warning' },
    )
    return true
  } catch {
    return false
  }
})

onMounted(() => {
  void load()
  void loadMcp()
  void loadImported()
})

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
const importing = ref(false)
const importDisplayName = ref('')
const importPlatform = ref('')
const importTarget = ref('')
const importResult = ref<ImportResult | null>(null)
const importedTables = ref<ImportedTableItem[]>([])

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
const importReady = computed(() => Boolean(effectiveImportPlatform.value))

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

/** el-upload 自定义上传：平台 + 文件 -> 按日期合并到平台表；同一天覆盖，新日期追加 */
async function runImport(options: { file: File }): Promise<void> {
  const platform = effectiveImportPlatform.value
  if (!platform) {
    ElMessage.warning('请先选择或输入平台，才能按平台合并到一张表')
    return
  }
  importing.value = true
  importResult.value = null
  try {
    const result = await importData(options.file, {
      platform,
      tableName: importTarget.value || undefined,
      displayName: importDisplayName.value,
      merge: true,
    })
    importResult.value = result
    // 导入后下一条对话自动带入这张表，避免“数据源导入的”仍被旧表/核心表抢走
    try {
      localStorage.setItem(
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
    const merged = result.fact && !result.fact.skipped ? result.fact.rows : 0
    const mergedTip = merged > 0 ? `，已并入分析主表 ${merged} 行` : ''
    ElMessage.success(
      result.created
        ? `已创建 ${result.table_name}，导入 ${result.imported_rows} 行${mergedTip}`
        : `已合并到 ${result.table_name}：导入 ${result.imported_rows} 行，替换旧数据 ${result.replaced_rows} 行${mergedTip}`,
    )
    importDisplayName.value = ''
    await loadImported()
  } catch (error) {
    if (!(await handleAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '导入失败，请检查文件格式')
    }
  } finally {
    importing.value = false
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

async function removeImported(item: ImportedTableItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除导入表「${item.display_name || item.table_name}」（${item.row_count} 行）？删除后不可恢复。`,
      '删除导入表',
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
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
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
      // 空密钥继承旧值：编辑时未改动的掩码项提交空串
      const old = next[mcpEditingIndex.value]
      draft.env = { ...old.env, ...draft.env }
      draft.headers = { ...old.headers, ...draft.headers }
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
          <el-tag v-if="dirty" size="small" type="warning" effect="light">未保存</el-tag>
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

      <section class="settings-card import-card">
        <div class="settings-card-head">
          <h2>导入真实数据</h2>
          <span class="muted">同一平台每天导入一次，自动按日期合并到一张表</span>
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
            :http-request="runImport"
            :disabled="importing || !importReady"
            class="import-uploader"
          >
            <el-button type="primary" plain :icon="Upload" :loading="importing" :disabled="!importReady">
              {{ importing ? '导入中…' : '选择文件导入' }}
            </el-button>
          </el-upload>
        </div>
        <div class="field-hint">
          <span>
            按「平台 + 日期」合并：同一天重复导入会覆盖当天数据，新日期自动追加。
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
          <span>该表尚未标记平台；首次合并会按上方平台归组，请确认平台选择正确。</span>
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
              </div>
              <span class="muted">
                {{ item.table_name }} · {{ item.row_count }} 行 ·
                {{ item.source_file || '手工导入' }}
              </span>
            </div>
            <div class="import-row-actions">
              <el-button size="small" @click="prepareImport(item)">追加数据</el-button>
              <el-button
                size="small"
                :icon="View"
                type="primary"
                plain
                @click="openPreview(item)"
              >
                预览
              </el-button>
              <el-button size="small" :icon="Delete" type="danger" plain @click="removeImported(item)" />
            </div>
          </div>
        </div>
      </section>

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
                :icon="Connection"
                @click="runMcpTest(index)"
              >
                测试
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
            暂无 MCP 服务。添加后，问数时超出投放范围的问题（如「查飞书文档」）会自动尝试调用外部工具。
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
            <el-button size="small" @click="openAddMcp">通用</el-button>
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
