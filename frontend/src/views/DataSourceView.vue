<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'

import { getSettings, updateSettings, usingMock } from '@/api'
import { ApiError, setSettingsToken } from '@/api/http'
import type { SettingsResponse, SettingsUpdate } from '@/api/types'

const settings = ref<SettingsResponse | null>(null)
const loading = ref(false)
const saving = ref(false)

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

async function save(): Promise<void> {
  const message = validateForm()
  if (message) {
    ElMessage.warning(message)
    return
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
    ElMessage.success('数据源设置已保存，新请求生效')
    window.dispatchEvent(new Event('ad-agent:settings-updated'))
  } catch (error) {
    if (await handleAuthError(error)) {
      applySettings(await updateSettings(payload))
    } else {
      ElMessage.error(error instanceof ApiError ? error.message : '请求失败，请稍后重试')
    }
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="settings-head">
        <div>
          <h1>数据源</h1>
          <p>配置数据库连接与查询约束，保存后对新请求生效。</p>
        </div>
        <div class="settings-head-actions">
          <el-tag size="small" effect="plain">{{ sourceLabel }}</el-tag>
          <el-button :loading="loading" @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" @click="save">保存设置</el-button>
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

      <el-form label-position="top" class="settings-form">
        <div class="settings-columns">
          <section class="settings-card">
            <div class="settings-card-head">
              <h2>数据库</h2>
              <span class="muted">MySQL 连接目标（账号密码请改 .env）</span>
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
    </div>
  </div>
</template>
