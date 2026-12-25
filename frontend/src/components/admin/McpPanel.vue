<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { ArrowDown, Connection, Delete, EditPen, Plus, Search, Setting } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  getMcpGatewayTools,
  getMcpServers,
  testDbConnection,
  testMcpServer,
  updateMcpGatewayTools,
  updateMcpServers,
} from '@/api'
import type { McpBuiltinTool, McpServerProfile, McpTestResult } from '@/api/types'
import { ApiError } from '@/api/http'
import { handleSettingsAuthError } from '@/utils/settingsAuth'

const props = defineProps<{
  active: boolean
  busy: boolean
  ensureSaved: () => Promise<boolean>
}>()

const emit = defineEmits<{
  (e: 'update:dbTesting', value: boolean): void
  (e: 'update:batchTesting', value: boolean): void
  (e: 'update:mcpTestingName', value: string): void
}>()

const dbTesting = ref(false)
function setDbTesting(value: boolean): void {
  dbTesting.value = value
  emit('update:dbTesting', value)
}

const mcpServers = ref<McpServerProfile[]>([])
const mcpLoading = ref(false)
const builtinTools = ref<McpBuiltinTool[]>([])
const builtinLoading = ref(false)
const builtinError = ref('')
const BUILTIN_GROUPS = [
  { key: 'report', label: '语义报表' },
  { key: 'query', label: '数据域查询' },
  { key: 'catalog', label: '目录与口径' },
]
const enabledBuiltinTools = computed(() => builtinTools.value.filter((tool) => tool.enabled))
const builtinGroups = computed(() => {
  const groups = BUILTIN_GROUPS.map((group) => ({
    ...group,
    tools: enabledBuiltinTools.value.filter((tool) => tool.category === group.key),
  }))
  const known = new Set(BUILTIN_GROUPS.map((group) => group.key))
  const extra = enabledBuiltinTools.value.filter((tool) => !known.has(tool.category))
  if (extra.length) groups.push({ key: 'other', label: '其他', tools: extra })
  return groups.filter((group) => group.tools.length)
})
const builtinCountLabel = computed(() => {
  const total = builtinTools.value.length
  const enabled = enabledBuiltinTools.value.length
  if (!total) return ''
  return enabled === total ? `${total} 个工具` : `已启用 ${enabled} / ${total}`
})
const managerVisible = ref(false)
const managerLoading = ref(false)
const managerSaving = ref(false)
const managerSearch = ref('')
const managerFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const managerTools = ref<McpBuiltinTool[]>([])
const managerDraft = ref<Record<string, boolean>>({})
const managerInitial = ref<Record<string, boolean>>({})
const managerEnabledCount = computed(
  () => managerTools.value.filter((tool) => managerDraft.value[tool.name] !== false).length,
)
const managerDirty = computed(() =>
  managerTools.value.some(
    (tool) => Boolean(managerDraft.value[tool.name]) !== Boolean(managerInitial.value[tool.name]),
  ),
)
const managerGroups = computed(() => {
  const keyword = managerSearch.value.trim().toLowerCase()
  const filtered = managerTools.value.filter((tool) => {
    const enabled = managerDraft.value[tool.name] !== false
    if (managerFilter.value === 'enabled' && !enabled) return false
    if (managerFilter.value === 'disabled' && enabled) return false
    if (!keyword) return true
    return (
      tool.name.toLowerCase().includes(keyword) ||
      tool.description.toLowerCase().includes(keyword) ||
      tool.category_label.toLowerCase().includes(keyword)
    )
  })
  const order = [...BUILTIN_GROUPS.map((group) => group.key), 'other']
  const map = new Map<string, { key: string; label: string; tools: McpBuiltinTool[] }>()
  for (const tool of filtered) {
    const key = tool.category || 'other'
    if (!map.has(key)) {
      map.set(key, { key, label: tool.category_label || '其他', tools: [] })
    }
    map.get(key)?.tools.push(tool)
  }
  return [...map.values()].sort((a, b) => {
    const left = order.indexOf(a.key)
    const right = order.indexOf(b.key)
    return (left < 0 ? 999 : left) - (right < 0 ? 999 : right)
  })
})
const mcpTestingName = ref('')
const mcpTestResult = ref<{ name: string; result: McpTestResult } | null>(null)
/** 测试结果里的工具清单默认折叠，避免一次列出几十个工具把整页撑高 */
const mcpToolsExpanded = ref(false)
const batchTesting = ref(false)
const mcpTestStatuses = ref<Record<string, McpTestResult>>({})

watch(batchTesting, (value) => emit('update:batchTesting', value))
watch(mcpTestingName, (value) => emit('update:mcpTestingName', value))

function loadMcpPanel(): void {
  void loadMcp()
  void loadBuiltinTools()
}

onMounted(() => {
  if (props.active) loadMcpPanel()
})
watch(
  () => props.active,
  (value) => {
    if (value) loadMcpPanel()
  },
)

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
    if (!(await handleSettingsAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : 'MCP 服务加载失败')
    }
  } finally {
    mcpLoading.value = false
  }
}

/** 读取网关内置工具目录（含停用状态）：展示当前启用工具，并供管理弹窗使用 */
async function loadBuiltinTools(): Promise<void> {
  builtinLoading.value = true
  builtinError.value = ''
  try {
    builtinTools.value = await getMcpGatewayTools()
  } catch (error) {
    builtinError.value = error instanceof Error ? error.message : '内置 MCP 工具加载失败'
  } finally {
    builtinLoading.value = false
  }
}

function toolStateMap(tools: McpBuiltinTool[]): Record<string, boolean> {
  return Object.fromEntries(tools.map((tool) => [tool.name, tool.enabled]))
}

async function openBuiltinManager(): Promise<void> {
  managerVisible.value = true
  managerLoading.value = true
  managerSearch.value = ''
  managerFilter.value = 'all'
  managerTools.value = []
  managerDraft.value = {}
  managerInitial.value = {}
  try {
    const tools = await getMcpGatewayTools()
    managerTools.value = tools
    managerDraft.value = toolStateMap(tools)
    managerInitial.value = toolStateMap(tools)
    builtinTools.value = tools
  } catch (error) {
    managerVisible.value = false
    if (!(await handleSettingsAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '内置 MCP 工具加载失败')
    }
  } finally {
    managerLoading.value = false
  }
}

function setManagerToolEnabled(name: string, value: boolean): void {
  managerDraft.value = { ...managerDraft.value, [name]: value }
}

function setAllManagerEnabled(): void {
  managerDraft.value = Object.fromEntries(
    managerTools.value.map((tool) => [tool.name, true]),
  )
}

async function saveBuiltinManager(): Promise<void> {
  if (managerSaving.value) return
  const disabledTools = managerTools.value
    .filter((tool) => managerDraft.value[tool.name] === false)
    .map((tool) => tool.name)
  managerSaving.value = true
  try {
    const tools = await updateMcpGatewayTools(disabledTools)
    managerTools.value = tools
    managerDraft.value = toolStateMap(tools)
    managerInitial.value = toolStateMap(tools)
    builtinTools.value = tools
    managerVisible.value = false
    ElMessage.success(
      disabledTools.length ? `已停用 ${disabledTools.length} 个内置工具` : '已启用全部内置工具',
    )
  } catch (error) {
    if (!(await handleSettingsAuthError(error))) {
      ElMessage.error(error instanceof Error ? error.message : '内置 MCP 工具保存失败')
    }
  } finally {
    managerSaving.value = false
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
    if (!(await handleSettingsAuthError(error))) {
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

function toggleMcpTools(): void {
  mcpToolsExpanded.value = !mcpToolsExpanded.value
}

function closeMcpTestResult(): void {
  mcpTestResult.value = null
  mcpToolsExpanded.value = false
}

async function runMcpTest(index: number): Promise<void> {
  const server = mcpServers.value[index]
  if (!server) return
  mcpTestingName.value = server.name
  mcpTestResult.value = null
  mcpToolsExpanded.value = false
  try {
    const result = await testMcpServer(server.name)
    rememberMcpTest(server.name, result)
    mcpToolsExpanded.value = false
    mcpTestResult.value = { name: server.name, result }
  } catch (error) {
    if (!(await handleSettingsAuthError(error))) {
      const result: McpTestResult = {
        ok: false,
        latency_ms: 0,
        tools: [],
        error: error instanceof Error ? error.message : '连接失败',
      }
      rememberMcpTest(server.name, result)
      mcpToolsExpanded.value = false
      mcpTestResult.value = { name: server.name, result }
    }
  } finally {
    mcpTestingName.value = ''
  }
}

/** 一键测试数据库和全部启用的 MCP 服务，结果保留在每行状态里 */
async function runAllTests(): Promise<void> {
  if (batchTesting.value || mcpTestingName.value || dbTesting.value || props.busy) return
  const targets = mcpServers.value.filter((server) => server.enabled)

  batchTesting.value = true
  closeMcpTestResult()
  const failed: string[] = []
  let passed = 0
  try {
    // 数据库测试读取后端已保存的配置；表单有改动时先静默保存
    const saved = await props.ensureSaved()
    if (!saved) {
      ElMessage.warning('数据库配置保存失败，已取消一键测试')
      return
    }

    setDbTesting(true)
    try {
      const dbResult = await testDbConnection()
      if (dbResult.ok) passed += 1
      else failed.push('数据库')
    } catch {
      failed.push('数据库')
    } finally {
      setDbTesting(false)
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
    setDbTesting(false)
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

defineExpose({
  loadMcp,
  runAllTests,
  batchTesting,
  mcpTestingName,
})
</script>

<template>
      <section v-show="active" class="settings-card mcp-builtin-card">
        <div class="settings-card-head">
          <div class="mcp-builtin-title">
            <h2>内置 MCP 工具</h2>
            <span class="muted">ad-reports 数据服务：按数据域提供取数</span>
          </div>
          <div class="mcp-builtin-head-actions">
            <el-button size="small" plain :icon="Setting" @click="openBuiltinManager">
              管理
            </el-button>
            <el-tag
              v-if="builtinTools.length"
              size="small"
              effect="light"
              round
              :type="enabledBuiltinTools.length < builtinTools.length ? 'warning' : undefined"
            >
              {{ builtinCountLabel }}
            </el-tag>
          </div>
        </div>
        <div v-loading="builtinLoading" class="mcp-builtin-body">
          <div v-if="builtinError" class="mcp-builtin-error" role="alert">
            <span>{{ builtinError }}</span>
            <el-button size="small" text type="primary" @click="loadBuiltinTools">重试</el-button>
          </div>
          <p v-else-if="!builtinLoading && !builtinTools.length" class="muted mcp-empty">
            暂无内置 MCP 工具
          </p>
          <p
            v-else-if="!builtinLoading && builtinTools.length && !enabledBuiltinTools.length"
            class="muted mcp-empty"
          >
            当前已停用全部内置 MCP 工具，可在「管理」中重新启用
          </p>
          <div v-else class="mcp-builtin-groups">
            <div v-for="group in builtinGroups" :key="group.key" class="mcp-builtin-group">
              <div class="mcp-builtin-group-head">
                <span>{{ group.label }}</span>
                <span class="muted">{{ group.tools.length }}</span>
              </div>
              <ul class="mcp-builtin-tools">
                <li v-for="tool in group.tools" :key="tool.name">
                  <code>{{ tool.name }}</code>
                  <span class="muted" :title="tool.description">{{ tool.description || '（无描述）' }}</span>
                </li>
              </ul>
            </div>
          </div>
        </div>
      </section>

      <el-dialog
        v-model="managerVisible"
        title="内置 MCP 工具管理"
        width="820px"
        append-to-body
        class="mcp-manager-dialog"
      >
        <p class="mcp-manager-intro">
          启用或停用内置工具；停用后 AI 对话、MCP 工具列表与外部 Key 调用均不可见、不可调用，保存后立即生效。
        </p>
        <div class="mcp-manager-toolbar">
          <el-input
            v-model="managerSearch"
            class="mcp-manager-search"
            placeholder="搜索工具名称、分组或说明"
            clearable
            :prefix-icon="Search"
          />
          <el-radio-group v-model="managerFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="enabled">已启用</el-radio-button>
            <el-radio-button value="disabled">已停用</el-radio-button>
          </el-radio-group>
          <span class="muted mcp-manager-count">
            已启用 {{ managerEnabledCount }} / {{ managerTools.length }}
          </span>
          <el-button
            size="small"
            text
            type="primary"
            :disabled="managerLoading || !managerTools.length || managerEnabledCount === managerTools.length"
            @click="setAllManagerEnabled"
          >
            全部启用
          </el-button>
        </div>
        <div v-loading="managerLoading" class="mcp-manager-body">
          <p v-if="!managerLoading && !managerGroups.length" class="muted mcp-empty">
            没有匹配的内置工具
          </p>
          <div v-for="group in managerGroups" :key="group.key" class="mcp-manager-group">
            <div class="mcp-builtin-group-head">
              <span>{{ group.label }}</span>
              <span class="muted">{{ group.tools.length }}</span>
            </div>
            <div
              v-for="tool in group.tools"
              :key="tool.name"
              class="mcp-manager-row"
              :class="{ 'is-disabled': managerDraft[tool.name] === false }"
            >
              <div class="mcp-manager-main">
                <div class="mcp-manager-name-line">
                  <code>{{ tool.name }}</code>
                  <el-tag
                    size="small"
                    effect="light"
                    :type="managerDraft[tool.name] === false ? 'info' : 'success'"
                  >
                    {{ managerDraft[tool.name] === false ? '已停用' : '已启用' }}
                  </el-tag>
                </div>
                <p class="mcp-manager-desc">{{ tool.description || '（无描述）' }}</p>
              </div>
              <el-switch
                :model-value="managerDraft[tool.name] !== false"
                :aria-label="`切换 ${tool.name} 启用状态`"
                @change="setManagerToolEnabled(tool.name, Boolean($event))"
              />
            </div>
          </div>
        </div>
        <template #footer>
          <el-button @click="managerVisible = false">取消</el-button>
          <el-button
            type="primary"
            :loading="managerSaving"
            :disabled="managerLoading || !managerDirty"
            @click="saveBuiltinManager"
          >
            保存
          </el-button>
        </template>
      </el-dialog>

      <section v-show="active" class="settings-card mcp-card">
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
            <div class="mcp-result-head">
              <div class="mcp-result-title">
                <strong>「{{ mcpTestResult.name }}」连接成功</strong>
                <span class="mcp-result-meta">{{ mcpTestResult.result.latency_ms }} ms</span>
                <span class="mcp-result-meta">{{ mcpTestResult.result.tools.length }} 个工具</span>
              </div>
              <div class="mcp-result-actions">
                <el-button
                  v-if="mcpTestResult.result.tools.length"
                  size="small"
                  text
                  type="primary"
                  :aria-expanded="mcpToolsExpanded"
                  @click="toggleMcpTools"
                >
                  {{ mcpToolsExpanded ? '收起工具列表' : '查看工具列表' }}
                  <el-icon class="mcp-result-arrow" :class="{ open: mcpToolsExpanded }"><ArrowDown /></el-icon>
                </el-button>
                <el-button size="small" text @click="closeMcpTestResult">关闭</el-button>
              </div>
            </div>
            <div
              v-if="mcpTestResult.result.tools.length"
              class="mcp-tools-collapse"
              :class="{ open: mcpToolsExpanded }"
            >
              <div class="mcp-tools-collapse-inner">
                <ul class="mcp-tool-list" :inert="!mcpToolsExpanded">
                  <li v-for="tool in mcpTestResult.result.tools" :key="tool.name">
                    <code>{{ tool.name }}</code>
                    <span class="muted">{{ tool.description || '（无描述）' }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </template>
          <template v-else>
            <div class="mcp-result-head">
              <div class="mcp-result-title">
                <strong>「{{ mcpTestResult.name }}」连接失败</strong>
                <span class="mcp-result-meta">未连接</span>
              </div>
              <div class="mcp-result-actions">
                <el-button size="small" text @click="closeMcpTestResult">关闭</el-button>
              </div>
            </div>
            <p class="muted">{{ mcpTestResult.result.error }}</p>
          </template>
        </div>
      </section>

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

</template>
