<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'

import {
  getSettings,
  testSettings,
  updateSettings,
  usingMock,
} from '@/api'
import { ApiError, setSettingsToken } from '@/api/http'
import type {
  ModelProfile,
  SettingsResponse,
  SettingsTestResult,
  SettingsUpdate,
} from '@/api/types'

const settings = ref<SettingsResponse | null>(null)
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const testResult = ref<SettingsTestResult | null>(null)

const models = ref<ModelProfile[]>([])
const activeModel = ref('')

const form = reactive({
  sql_timeout_sec: 10,
  sql_max_rows: 500,
  mysql_host: '',
  mysql_port: 3306,
  mysql_db: '',
})

const sourceLabel = computed(() =>
  settings.value?.source === 'browser' ? '浏览器本地' : '后端持久化',
)

function applySettings(data: SettingsResponse): void {
  settings.value = data
  form.sql_timeout_sec = data.sql_timeout_sec
  form.sql_max_rows = data.sql_max_rows
  form.mysql_host = data.mysql_host
  form.mysql_port = data.mysql_port
  form.mysql_db = data.mysql_db
  models.value = (data.llm_models || []).map((item) => ({ ...item, api_key: '' }))
  if (!models.value.length) {
    models.value = [
      {
        name: data.llm_model || '默认模型',
        base_url: data.llm_base_url,
        model: data.llm_model,
        timeout_sec: data.llm_timeout_sec,
        api_key: '',
        api_key_masked: data.llm_api_key_masked,
      },
    ]
  }
  activeModel.value = data.llm_active_model || models.value[0]?.name || ''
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

function validateModels(): string | null {
  if (!models.value.length) return '至少保留一个模型配置'
  const names = new Set<string>()
  for (const [index, item] of models.value.entries()) {
    const name = item.name.trim()
    if (!name) return `第 ${index + 1} 个模型缺少名称`
    if (names.has(name)) return `模型名称重复：${name}`
    names.add(name)
    if (!/^https?:\/\//i.test(item.base_url.trim())) {
      return `模型「${name}」的 Base URL 需以 http:// 或 https:// 开头`
    }
    if (!item.model.trim()) return `模型「${name}」缺少模型名`
    if (item.timeout_sec < 5 || item.timeout_sec > 300) {
      return `模型「${name}」的超时需在 5~300 秒之间`
    }
  }
  if (!names.has(activeModel.value)) return '请选择一个当前使用的模型'
  return null
}

function validateForm(): string | null {
  const modelMessage = validateModels()
  if (modelMessage) return modelMessage
  if (form.sql_timeout_sec < 1 || form.sql_timeout_sec > 120) return '查询超时需在 1~120 秒之间'
  if (form.sql_max_rows < 1 || form.sql_max_rows > 5000) return '最大结果行数需在 1~5000 之间'
  if (!form.mysql_host.trim()) return '数据库主机不能为空'
  if (form.mysql_port < 1 || form.mysql_port > 65535) return '数据库端口需在 1~65535 之间'
  if (!form.mysql_db.trim()) return '数据库名不能为空'
  return null
}

async function runSettingsAction(action: () => Promise<void>): Promise<void> {
  try {
    await action()
  } catch (error) {
    if (await handleAuthError(error)) {
      await action()
      return
    }
    ElMessage.error(error instanceof ApiError ? error.message : '请求失败，请稍后重试')
  }
}

async function save(): Promise<void> {
  const message = validateForm()
  if (message) {
    ElMessage.warning(message)
    return
  }

  const payload: SettingsUpdate = {
    llm_models: models.value.map((item) => ({
      name: item.name.trim(),
      base_url: item.base_url.trim(),
      model: item.model.trim(),
      timeout_sec: item.timeout_sec,
      api_key: item.api_key?.trim() ? item.api_key.trim() : undefined,
      api_key_masked: item.api_key_masked,
      configured: item.configured,
    })),
    llm_active_model: activeModel.value,
    sql_timeout_sec: form.sql_timeout_sec,
    sql_max_rows: form.sql_max_rows,
    mysql_host: form.mysql_host.trim(),
    mysql_port: form.mysql_port,
    mysql_db: form.mysql_db.trim(),
  }

  saving.value = true
  await runSettingsAction(async () => {
    applySettings(await updateSettings(payload))
    ElMessage.success('设置已保存，新请求生效')
    window.dispatchEvent(new Event('ad-agent:settings-updated'))
  })
  saving.value = false
}

async function runTest(): Promise<void> {
  testing.value = true
  testResult.value = null
  await runSettingsAction(async () => {
    testResult.value = await testSettings()
  })
  testing.value = false
}

function addModel(): void {
  models.value.push({
    name: `模型 ${models.value.length + 1}`,
    base_url: '',
    model: '',
    timeout_sec: 60,
    api_key: '',
  })
}

async function removeModel(index: number): Promise<void> {
  if (models.value.length <= 1) {
    ElMessage.warning('至少保留一个模型配置')
    return
  }
  try {
    await ElMessageBox.confirm(`确定删除「${models.value[index].name}」吗？`, '删除模型', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  const [removed] = models.value.splice(index, 1)
  if (activeModel.value === removed?.name) activeModel.value = models.value[0]?.name || ''
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner">
      <header class="settings-head">
        <div>
          <h1>设置</h1>
          <p>配置模型接入与查询约束，保存后对新请求生效。</p>
        </div>
        <el-tag size="small" effect="plain">{{ sourceLabel }}</el-tag>
      </header>

      <el-alert
        v-if="usingMock"
        type="info"
        :closable="false"
        show-icon
        title="当前为本地模拟模式"
        description="设置仅保存在浏览器 localStorage，不会影响后端；联调时请将 VITE_USE_MOCK 设为 false。"
      />

      <el-form label-position="top" class="settings-form">
        <section class="settings-card">
          <div class="settings-card-head">
            <h2>模型接入</h2>
            <span class="muted">可配置多个模型，选择当前使用项</span>
            <el-button size="small" class="head-action" :loading="testing" @click="runTest">
              测试当前模型
            </el-button>
          </div>

          <div v-for="(model, index) in models" :key="index" class="model-row">
            <div class="model-row-head">
              <el-radio v-model="activeModel" :value="model.name" class="model-active">
                当前使用
              </el-radio>
              <el-input v-model="model.name" class="model-name" placeholder="配置名称，如 LongCat-2.5" />
              <el-button text type="danger" @click="removeModel(index)">删除</el-button>
            </div>
            <el-form-item label="Base URL">
              <el-input v-model="model.base_url" placeholder="https://api.longcat.chat/openai/v1" />
            </el-form-item>
            <div class="form-grid">
              <el-form-item label="模型名">
                <el-input v-model="model.model" placeholder="LongCat-2.5" />
              </el-form-item>
              <el-form-item label="请求超时（秒）">
                <el-input-number
                  v-model="model.timeout_sec"
                  :min="5"
                  :max="300"
                  controls-position="right"
                  class="full-width"
                />
              </el-form-item>
            </div>
            <el-form-item label="API Key">
              <el-input
                v-model="model.api_key"
                type="password"
                show-password
                autocomplete="new-password"
                :placeholder="model.configured ? '已配置，留空表示不修改' : '请输入 API Key'"
              />
              <div class="field-hint">
                <span>当前 Key：{{ model.api_key_masked || '未配置' }}</span>
                <span>保存后只返回掩码，不回显完整密钥</span>
              </div>
            </el-form-item>
          </div>

          <el-button class="add-model" @click="addModel">添加模型</el-button>

          <el-alert
            v-if="testResult"
            :type="testResult.ok ? 'success' : 'error'"
            :closable="false"
            show-icon
            class="test-result"
            :title="
              testResult.ok
                ? `连接成功 · ${testResult.model} · ${testResult.latency_ms} ms`
                : `连接失败 · ${testResult.error || '未知错误'}`
            "
          />
        </section>

        <section class="settings-card">
          <div class="settings-card-head">
            <h2>查询约束</h2>
            <span class="muted">只读执行与自动 LIMIT</span>
          </div>

          <div class="form-grid">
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
          </div>
        </section>

        <section class="settings-card">
          <div class="settings-card-head">
            <h2>数据库</h2>
            <span class="muted">MySQL 连接目标（账号密码请改 .env）</span>
          </div>

          <div class="form-grid">
            <el-form-item label="主机">
              <el-input v-model="form.mysql_host" placeholder="127.0.0.1" />
            </el-form-item>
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
        </section>

        <div class="settings-actions">
          <el-button :loading="loading" @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" @click="save">保存设置</el-button>
        </div>
      </el-form>
    </div>
  </div>
</template>

<style scoped>
.model-row {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 12px;
}

.model-row-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
}

.model-name {
  max-width: 280px;
}

.model-active {
  margin-right: 0;
}

.add-model {
  width: 100%;
  margin-bottom: 8px;
}

.task-create {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
}

.task-name {
  max-width: 180px;
}

.task-frequency {
  width: 110px;
}

.task-time {
  width: 130px;
}

.task-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.task-item {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 12px;
}

.task-item-head,
.task-item-body,
.task-item-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.task-item-head {
  margin-bottom: 8px;
}

.task-item-body {
  margin-bottom: 8px;
}

.task-item-body .el-input {
  flex: 1;
  min-width: 240px;
}

.task-item-meta {
  color: var(--muted);
  font-size: 12px;
}

.task-status.success {
  color: var(--el-color-success);
}

.task-status.failed,
.task-status.running {
  color: var(--el-color-danger);
}

.task-error {
  margin: 6px 0 0;
  color: var(--el-color-danger);
  font-size: 12px;
}

.task-empty {
  color: var(--muted);
  font-size: 13px;
}

.report-pre {
  max-height: 60vh;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.6;
}
</style>
