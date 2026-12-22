<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { CopyDocument, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { exportAuditLogs, getAuditLogs, type AuditExportFormat } from '@/api'
import type { AuditLogItem } from '@/api/types'
import AsyncState from '@/components/common/AsyncState.vue'
import ExportDropdown from '@/components/common/ExportDropdown.vue'

const AUDIT_EXPORT_OPTIONS = [
  { value: 'xlsx', label: 'Excel 表格（.xlsx）' },
  { value: 'csv', label: 'CSV（.csv）' },
  { value: 'json', label: 'JSON（.json）', divided: true },
]
const AUDIT_EXPORT_LABELS: Record<AuditExportFormat, string> = {
  xlsx: 'Excel 表格',
  csv: 'CSV',
  json: 'JSON',
}

const ACTION_OPTIONS = [
  { value: '', label: '全部动作' },
  { value: 'login', label: '登录' },
  { value: 'logout', label: '退出' },
  { value: 'chat', label: '对话' },
  { value: 'report', label: '报告' },
  { value: 'file_parse', label: '附件解析' },
  { value: 'data_import', label: '数据导入' },
  { value: 'data_table_delete', label: '删除数据表' },
  { value: 'settings_update', label: '修改设置' },
  { value: 'task_manage', label: '定时任务' },
  { value: 'skill_manage', label: '技能管理' },
  { value: 'mcp_manage', label: 'MCP 管理' },
  { value: 'memory_manage', label: '记忆管理' },
  { value: 'feedback', label: '反馈' },
  { value: 'knowledge_learn', label: 'AI 学习' },
  { value: 'knowledge_learn_pause', label: '暂停 AI 学习' },
  { value: 'knowledge_learn_mode', label: 'AI 学习方式' },
  { value: 'knowledge_manage', label: '知识库管理' },
  { value: 'knowledge_consolidate', label: 'AI 整合知识' },
  { value: 'video_render', label: '视频渲染' },
  { value: 'material_upload', label: '素材上传' },
  { value: 'material_manage', label: '素材管理' },
]

const ACTION_LABELS: Record<string, string> = {
  login: '登录',
  logout: '退出',
  chat: '对话',
  report: '报告',
  file_parse: '附件解析',
  data_import: '数据导入',
  data_table_delete: '删除数据表',
  settings_update: '修改设置',
  task_manage: '定时任务',
  skill_manage: '技能管理',
  mcp_manage: 'MCP 管理',
  memory_manage: '记忆管理',
  feedback: '反馈',
  knowledge_learn: 'AI 学习',
  knowledge_learn_pause: '暂停 AI 学习',
  knowledge_learn_mode: 'AI 学习方式',
  knowledge_manage: '知识库管理',
  knowledge_consolidate: 'AI 整合知识',
  video_render: '视频渲染',
  material_upload: '素材上传',
  material_manage: '素材管理',
}

const logs = ref<AuditLogItem[]>([])
const loading = ref(false)
const loaded = ref(false)
const exporting = ref(false)
const errorText = ref('')
const action = ref('')
const keyword = ref('')
const limit = ref(50)
const expandedId = ref<number | null>(null)
let loadSeq = 0

const hasFilter = computed(() => Boolean(action.value || keyword.value.trim()))
const successful = computed(() => logs.value.filter((item) => item.status_code < 400).length)
const failed = computed(() => logs.value.filter((item) => item.status_code >= 400).length)

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const res = await getAuditLogs({
      limit: limit.value,
      action: action.value || undefined,
      keyword: keyword.value.trim() || undefined,
    })
    if (seq !== loadSeq) return
    logs.value = res.items
    loaded.value = true
  } catch (error) {
    if (seq !== loadSeq) return
    errorText.value = error instanceof Error ? error.message : '审计日志加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function actionLabel(item: AuditLogItem): string {
  return ACTION_LABELS[item.action] || '其他写操作'
}

function detailObject(value: unknown): Record<string, unknown> | null {
  if (value == null || value === '') return null
  if (typeof value === 'string') {
    try {
      const parsed = JSON.parse(value)
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
    } catch {
      return null
    }
  }
  return typeof value === 'object' ? (value as Record<string, unknown>) : null
}

function auditSummary(item: AuditLogItem): string {
  const detail = detailObject(item.detail)
  const summary = detail?.summary
  return typeof summary === 'string' ? summary : ''
}

function statusClass(code: number): string {
  if (code >= 500) return 'bad'
  if (code >= 400) return 'warn'
  return 'ok'
}

function detailText(value: unknown): string {
  if (value == null || value === '') return ''
  if (typeof value === 'string') {
    try {
      return JSON.stringify(JSON.parse(value), null, 2)
    } catch {
      return value
    }
  }
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function toggleDetail(id: number): void {
  expandedId.value = expandedId.value === id ? null : id
}

async function copyText(value: string, tip: string): Promise<void> {
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
    ElMessage.success(tip)
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

async function exportLogs(format: string): Promise<void> {
  if (exporting.value) return
  const ext = (['csv', 'xlsx', 'json'].includes(format) ? format : 'csv') as AuditExportFormat
  const label = AUDIT_EXPORT_LABELS[ext]
  exporting.value = true
  try {
    const blob = await exportAuditLogs({
      limit: 2000,
      action: action.value || undefined,
      keyword: keyword.value.trim() || undefined,
      format: ext,
    })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    const now = new Date()
    const pad = (n: number) => String(n).padStart(2, '0')
    const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
    link.href = url
    link.download = `audit_logs_${stamp}.${ext}`
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    ElMessage.success(
      hasFilter.value
        ? `已按当前筛选导出 ${label}（最近 2000 条）`
        : `已导出 ${label}（最近 2000 条）`,
    )
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '导出失败，请稍后重试')
  } finally {
    exporting.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>操作审计</h1>
          <p>记录所有写操作：谁在什么时候对什么做了什么（登录、对话、导入、设置、任务、积分与用户管理）。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain" type="success">成功 {{ successful }}</el-tag>
          <el-tag v-if="failed" size="small" effect="plain" type="danger">失败 {{ failed }}</el-tag>
          <el-button :loading="loading" @click="load()"><el-icon><Refresh /></el-icon>刷新</el-button>
        </div>
      </header>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>审计记录</h2>
          <span class="muted">按时间倒序 · 当前显示 {{ logs.length }} 条</span>
        </div>

        <div class="audit-toolbar">
          <el-select v-model="action" class="audit-action" placeholder="全部动作" @change="load()">
            <el-option
              v-for="item in ACTION_OPTIONS"
              :key="item.value || 'all'"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
          <el-input
            v-model="keyword"
            class="audit-search"
            clearable
            placeholder="搜索用户名 / 路径 / 追踪码 / 动作 / 详情"
            @keyup.enter="load()"
            @clear="load()"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <el-select v-model="limit" class="audit-limit" @change="load()">
            <el-option :value="50" label="最近 50 条" />
            <el-option :value="100" label="最近 100 条" />
            <el-option :value="200" label="最近 200 条" />
          </el-select>
          <el-button @click="load()">查询</el-button>
          <ExportDropdown
            :options="AUDIT_EXPORT_OPTIONS"
            :loading="exporting"
            :disabled="loading || (!loaded && !logs.length)"
            title="按当前筛选条件导出最近 2000 条记录"
            @command="exportLogs"
          />
        </div>

        <div v-if="loading && !loaded" class="audit-state">
          <AsyncState variant="loading" title="正在加载审计记录…" />
        </div>
        <div v-else-if="errorText && !loaded" class="audit-state">
          <AsyncState
            variant="error"
            title="审计记录加载失败"
            :description="errorText"
            @retry="load()"
          />
        </div>
        <template v-else>
          <AsyncState
            v-if="errorText"
            inline
            variant="error"
            title="刷新失败，以下为上一次成功加载的记录（可能不符合当前筛选条件）"
            :description="errorText"
            @retry="load()"
          />
          <div v-if="logs.length" v-loading="loading && logs.length" class="audit-list">
            <article v-for="item in logs" :key="item.id" class="audit-item">
            <div class="audit-row">
              <el-tag size="small" effect="light" class="audit-badge">
                {{ actionLabel(item) }}
              </el-tag>
              <span class="audit-user" :title="item.user_id ? `账号 ID：${item.user_id}` : ''">
                {{ item.username || item.user_id || '匿名/系统' }}
              </span>
              <span class="audit-method" :class="item.method.toLowerCase()">{{ item.method }}</span>
              <span class="audit-path" :title="item.path">{{ item.path }}</span>
              <span class="audit-status" :class="statusClass(item.status_code)">
                {{ item.status_code || '—' }}
              </span>
              <span class="audit-time">{{ item.created_at }}</span>
            </div>
            <div class="audit-sub">
              <span v-if="auditSummary(item)" class="audit-summary">{{ auditSummary(item) }}</span>
              <button
                v-if="item.request_id"
                type="button"
                class="audit-trace"
                title="点击复制追踪码"
                @click="copyText(item.request_id, '追踪码已复制')"
              >
                <el-icon :size="11"><CopyDocument /></el-icon>
                {{ item.request_id }}
              </button>
              <button
                v-if="item.detail"
                type="button"
                class="audit-detail-toggle"
                @click="toggleDetail(item.id)"
              >
                {{ expandedId === item.id ? '收起详情' : '查看详情' }}
              </button>
            </div>
            <pre v-if="expandedId === item.id && item.detail" class="audit-detail">{{
              detailText(item.detail)
            }}</pre>
          </article>
          </div>
          <AsyncState
            v-else
            variant="empty"
            :title="hasFilter ? '没有匹配的审计记录' : '暂无审计记录'"
            :description="
              hasFilter
                ? '换个关键词、动作或时间范围试试，或清空筛选查看全部记录。'
                : '登录、对话、导入、设置修改等写操作会自动记录在这里。'
            "
          />
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.audit-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.audit-action {
  width: 150px;
}

.audit-search {
  flex: 1;
  min-width: 220px;
}

.audit-limit {
  width: 130px;
}

.audit-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.audit-item {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-2, rgba(127, 127, 127, 0.05));
}

.audit-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}

.audit-badge {
  flex: none;
}

.audit-user {
  flex: none;
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text);
}

.audit-method {
  flex: none;
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 10.5px;
  font-weight: 700;
  color: #1d4ed8;
  background: rgba(59, 130, 246, 0.12);
}

.audit-method.delete,
.audit-method.patch {
  color: #b45309;
  background: rgba(245, 158, 11, 0.14);
}

.audit-method.post {
  color: #15803d;
  background: rgba(34, 197, 94, 0.12);
}

.audit-path {
  flex: 1;
  min-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--text-secondary, #57606a);
}

.audit-status {
  flex: none;
  min-width: 30px;
  text-align: center;
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.audit-status.ok {
  color: #15803d;
  background: rgba(34, 197, 94, 0.12);
}

.audit-status.warn {
  color: #b45309;
  background: rgba(245, 158, 11, 0.14);
}

.audit-status.bad {
  color: #b91c1c;
  background: rgba(239, 68, 68, 0.12);
}

.audit-time {
  flex: none;
  font-size: 11.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.audit-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-top: 6px;
  padding-left: 2px;
}

.audit-summary {
  font-size: 12px;
  line-height: 1.5;
  color: var(--text);
  word-break: break-word;
}

.audit-trace {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--muted);
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  cursor: pointer;
}

.audit-trace:hover {
  color: var(--brand, #2563eb);
}

.audit-detail-toggle {
  border: none;
  background: transparent;
  color: var(--brand, #2563eb);
  font-size: 11.5px;
  cursor: pointer;
  padding: 0;
}

.audit-detail {
  margin: 8px 0 0;
  padding: 8px 10px;
  max-height: 240px;
  overflow: auto;
  border-radius: 8px;
  background: var(--app-bg, rgba(127, 127, 127, 0.08));
  font-size: 11.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
  color: var(--text-secondary, #57606a);
}

.audit-state {
  margin: 4px 0;
}

@media (max-width: 720px) {
  .audit-search {
    min-width: 160px;
  }

  .audit-time {
    width: 100%;
  }
}
</style>