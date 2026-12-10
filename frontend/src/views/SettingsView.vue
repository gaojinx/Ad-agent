<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'

import { Plus } from '@element-plus/icons-vue'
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
/** 视觉模型名：图片解析用，留空表示未配置 */
const visionModel = ref('')

const editorVisible = ref(false)
const editingIndex = ref(-1)
const draft = reactive<ModelProfile>({
  name: '',
  base_url: '',
  model: '',
  timeout_sec: 60,
  context_window: 128000,
  api_key: '',
})

const sourceLabel = computed(() =>
  settings.value?.source === 'browser' ? '浏览器本地' : '后端持久化',
)

const configuredCount = computed(
  () => models.value.filter((item) => item.configured || !!item.api_key?.trim()).length,
)

const baseline = ref('')

function formSnapshot(): string {
  return JSON.stringify({
    models: models.value.map((item) => ({
      name: item.name,
      base_url: item.base_url,
      model: item.model,
      timeout_sec: item.timeout_sec,
      context_window: item.context_window,
      api_key: item.api_key ?? '',
      api_key_masked: item.api_key_masked ?? '',
      configured: item.configured ?? false,
    })),
    activeModel: activeModel.value,
    visionModel: visionModel.value,
  })
}

const dirty = computed(
  () => !!settings.value && baseline.value !== '' && formSnapshot() !== baseline.value,
)

function applySettings(data: SettingsResponse): void {
  settings.value = data
  models.value = (data.llm_models || []).map((item) => ({
    ...item,
    context_window: Number(item.context_window) || data.llm_context_window || 128000,
    api_key: '',
  }))
  if (!models.value.length) {
    models.value = [
      {
        name: data.llm_model || '默认模型',
        base_url: data.llm_base_url,
        model: data.llm_model,
        timeout_sec: data.llm_timeout_sec,
        context_window: data.llm_context_window || 128000,
        api_key: '',
        api_key_masked: data.llm_api_key_masked,
      },
    ]
  }
  activeModel.value = data.llm_active_model || models.value[0]?.name || ''
  visionModel.value = data.vision_model ?? ''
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
    if (item.context_window < 2048 || item.context_window > 2_000_000) {
      return `模型「${name}」的上下文窗口需在 2,048~2,000,000 tokens 之间`
    }
  }
  if (!names.has(activeModel.value)) return '请选择一个当前使用的模型'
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
  const message = validateModels()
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
      context_window: item.context_window,
      api_key: item.api_key?.trim() ? item.api_key.trim() : undefined,
      api_key_masked: item.api_key_masked,
      configured: item.configured,
    })),
    llm_active_model: activeModel.value,
    vision_model: visionModel.value.trim(),
  }

  saving.value = true
  await runSettingsAction(async () => {
    applySettings(await updateSettings(payload))
    ElMessage.success('模型配置已保存，新请求生效')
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

function openAddModel(): void {
  editingIndex.value = -1
  draft.name = `模型 ${models.value.length + 1}`
  draft.base_url = ''
  draft.model = ''
  draft.timeout_sec = 60
  draft.context_window = 128000
  draft.api_key = ''
  editorVisible.value = true
}

function openEditModel(index: number): void {
  const target = models.value[index]
  if (!target) return
  editingIndex.value = index
  draft.name = target.name
  draft.base_url = target.base_url
  draft.model = target.model
  draft.timeout_sec = target.timeout_sec
  draft.context_window = target.context_window || settings.value?.llm_context_window || 128000
  draft.api_key = ''
  editorVisible.value = true
}

function validateDraft(): string | null {
  const name = draft.name.trim()
  if (!name) return '配置名称不能为空'
  if (models.value.some((item, index) => index !== editingIndex.value && item.name.trim() === name)) {
    return `模型名称重复：${name}`
  }
  if (!/^https?:\/\//i.test(draft.base_url.trim())) return 'Base URL 需以 http:// 或 https:// 开头'
  if (!draft.model.trim()) return '模型名不能为空'
  if (draft.timeout_sec < 5 || draft.timeout_sec > 300) return '超时需在 5~300 秒之间'
  if (draft.context_window < 2048 || draft.context_window > 2_000_000) {
    return '上下文窗口需在 2,048~2,000,000 tokens 之间'
  }
  return null
}

function saveModel(): void {
  const message = validateDraft()
  if (message) {
    ElMessage.warning(message)
    return
  }
  if (editingIndex.value >= 0) {
    const target = models.value[editingIndex.value]
    if (!target) return
    const oldName = target.name
    target.name = draft.name.trim()
    target.base_url = draft.base_url.trim()
    target.model = draft.model.trim()
    target.timeout_sec = draft.timeout_sec
    target.context_window = draft.context_window
    if (draft.api_key?.trim()) target.api_key = draft.api_key.trim()
    if (activeModel.value === oldName) activeModel.value = target.name
  } else {
    models.value.push({
      name: draft.name.trim(),
      base_url: draft.base_url.trim(),
      model: draft.model.trim(),
      timeout_sec: draft.timeout_sec,
      context_window: draft.context_window,
      api_key: draft.api_key?.trim() || '',
      api_key_masked: '',
      configured: false,
    })
  }
  editorVisible.value = false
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

onBeforeRouteLeave(async () => {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm(
      '当前有未保存的模型配置，离开后修改会丢失。确定离开吗？',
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
})
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>AI 模型配置</h1>
          <p>配置模型接入与当前使用模型，保存后对新请求生效。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">{{ sourceLabel }}</el-tag>
          <el-tag v-if="dirty" size="small" type="warning" effect="light">未保存</el-tag>
          <el-button :loading="loading" @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" :disabled="!dirty" @click="save">
            保存设置
          </el-button>
        </div>
      </header>

      <el-alert
        v-if="usingMock"
        type="info"
        :closable="false"
        show-icon
        title="当前为本地模拟模式"
        description="设置仅保存在浏览器 localStorage，不会影响后端；联调时请将 VITE_USE_MOCK 设为 false。"
      />

      <div class="list-toolbar">
        <span class="muted">共 {{ models.length }} 个模型配置，已配置密钥 {{ configuredCount }} 个</span>
        <div class="toolbar-end">
          <el-button :loading="testing" @click="runTest">测试当前模型</el-button>
          <el-button type="primary" :icon="Plus" @click="openAddModel">添加模型</el-button>
        </div>
      </div>

      <div v-if="testResult" class="callout" :class="testResult.ok ? '' : 'danger'">
        <strong>
          {{ testResult.ok ? `连接成功 · ${testResult.model}` : `连接失败 · ${testResult.error || '未知错误'}` }}
        </strong>
        <p>{{ testResult.ok ? `延迟 ${testResult.latency_ms} ms` : '请检查 Base URL 与 API Key 后重试' }}</p>
      </div>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head model-head">
            <span>配置名称</span>
            <span>模型名</span>
            <span>上下文窗口</span>
            <span>超时</span>
            <span>当前使用</span>
            <span>操作</span>
          </div>

          <div v-for="(model, index) in models" :key="index" class="list-row model-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="model.name">{{ model.name }}</div>
              <div class="list-cell-sub" :title="model.base_url">{{ model.base_url }}</div>
            </div>

            <div class="list-cell">
              <div class="list-cell-strong">{{ model.model }}</div>
              <div class="list-cell-sub">{{ model.api_key_masked || '未配置密钥' }}</div>
            </div>

            <div class="list-cell list-cell-sub">
              {{ Math.round(model.context_window / 1000) }}K tokens
            </div>

            <div class="list-cell list-cell-sub">{{ model.timeout_sec }} 秒</div>

            <div class="list-cell">
              <el-tag v-if="activeModel === model.name" size="small" type="success" effect="light">
                当前使用
              </el-tag>
              <button v-else class="row-action pill" type="button" @click="activeModel = model.name">
                设为当前
              </button>
            </div>

            <div class="list-cell list-actions">
              <button class="row-action" type="button" @click="openEditModel(index)">编辑</button>
              <button class="row-action danger" type="button" @click="removeModel(index)">删除</button>
            </div>
          </div>
        </div>
      </div>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>视觉模型</h2>
          <span class="muted">图片解析使用；留空表示未配置，上传图片会被前置拦截</span>
        </div>
        <el-form label-position="top">
          <el-form-item label="视觉模型名">
            <el-input
              v-model="visionModel"
              maxlength="128"
              placeholder="如 LongCat-2.5（需支持图片输入），随「保存设置」一起生效"
            />
          </el-form-item>
          <div class="field-hint">
            <span>复用当前模型的 Base URL 与 API Key；如需独立视觉服务，请在 .env 配置 VISION_* 变量</span>
          </div>
        </el-form>
      </section>
    </div>

    <el-dialog
      v-model="editorVisible"
      :title="editingIndex >= 0 ? '编辑模型' : '添加模型'"
      width="520px"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item label="配置名称">
          <el-input v-model="draft.name" maxlength="64" placeholder="如 LongCat-2.5" />
        </el-form-item>
        <el-form-item label="Base URL">
          <el-input v-model="draft.base_url" placeholder="https://api.longcat.chat/openai/v1" />
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="模型名">
            <el-input v-model="draft.model" placeholder="LongCat-2.5" />
          </el-form-item>
          <el-form-item label="请求超时（秒）">
            <el-input-number
              v-model="draft.timeout_sec"
              :min="5"
              :max="300"
              controls-position="right"
              class="full-width"
            />
          </el-form-item>
        </div>
        <el-form-item label="上下文窗口（tokens）">
          <el-input-number
            v-model="draft.context_window"
            :min="2048"
            :max="2000000"
            :step="8192"
            controls-position="right"
            class="full-width"
          />
          <div class="field-hint">
            <span>自动压缩按当前模型的窗口计算预算；按模型实际能力填写，如 128000 或 64000</span>
          </div>
        </el-form-item>
        <el-form-item label="API Key">
          <el-input
            v-model="draft.api_key"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="
              editingIndex >= 0 && models[editingIndex]?.configured
                ? '已配置，留空表示不修改'
                : '请输入 API Key'
            "
          />
          <div v-if="editingIndex >= 0" class="field-hint">
            <span>当前 Key：{{ models[editingIndex]?.api_key_masked || '未配置' }}</span>
            <span>保存后只返回掩码，不回显完整密钥</span>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" @click="saveModel">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>
