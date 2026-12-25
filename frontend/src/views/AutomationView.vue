<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { Refresh, Timer, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'

import { getAutomationOverview, runAutomationNow } from '@/api/automation'
import type { AutomationItem, AutomationOverview, AutomationTemplate } from '@/api/automation'
import { can } from '@/utils/permissions'
import { useAuthStore } from '@/stores/auth'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const loading = ref(false)
const error = ref('')
const overview = ref<AutomationOverview | null>(null)
const runningKey = ref('')

/** 页签：与 route.query.tab 保持同步（M10 风格的 URL 化入口） */
type TabKey = 'all' | 'tasks' | 'digest' | 'alerts'
const TAB_OPTIONS: Array<{ value: TabKey; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'tasks', label: '定时任务' },
  { value: 'digest', label: '简报' },
  { value: 'alerts', label: '告警与巡检' },
]
const activeTab = computed<TabKey>(() => {
  const wanted = typeof route.query.tab === 'string' ? route.query.tab : ''
  return TAB_OPTIONS.some((item) => item.value === wanted) ? (wanted as TabKey) : 'all'
})

function selectTab(tab: TabKey): void {
  void router.replace({ path: '/automation', query: { ...route.query, tab } })
}

/** 摘要清洗 Markdown 标记，避免把 # 标题、** 加粗原样展示给使用者 */
function plainSummary(raw: string): string {
  const text = String(raw || '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/[`*_~]/g, '')
    .replace(/^#{1,6}\s*/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/\s+/g, ' ')
    .trim()
  return text || '—'
}

const autoTabsEl = ref<HTMLElement | null>(null)
const {
  indicator: autoTabIndicator,
  pulse: autoTabPulse,
  measure: measureAutoTabs,
  pulseIndicator: pulseAutoTab,
  observe: observeAutoTabs,
} = useCapsuleIndicator(autoTabsEl, '.auto-tab.active')

watch(activeTab, async () => {
  await nextTick()
  measureAutoTabs()
  pulseAutoTab()
})

/** 管理员才能执行写操作（与各原接口权限一致） */
const canRun = computed(() => can(authStore, 'taskManage'))

/** 按分组展示自动化项：组内按最近状态排序（失败在前） */
const groups = computed(() => {
  const data = overview.value
  if (!data) return []
  const order: Record<string, number> = { failed: 0, ok: 1, idle: 2 }
  const sortItems = (items: AutomationItem[]): AutomationItem[] =>
    [...items].sort((a, b) => (order[a.last_status] ?? 3) - (order[b.last_status] ?? 3))
  const result = data.groups.map((group) => ({ ...group, items: sortItems(group.items) }))
  if (activeTab.value === 'all') return result
  const key = activeTab.value === 'tasks' ? 'tasks' : activeTab.value
  const wanted = result.filter((group) => group.key === key || (key === 'tasks' && group.key === 'builtin'))
  return wanted
})

function statusLabel(status: string): string {
  return status === 'ok' ? '正常' : status === 'failed' ? '异常' : '未运行'
}

function statusTagType(status: string): 'success' | 'danger' | 'info' {
  return status === 'ok' ? 'success' : status === 'failed' ? 'danger' : 'info'
}

function formatTime(value: string): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(0, 16).replace('T', ' ')
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    overview.value = await getAutomationOverview()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '自动化配置加载失败'
  } finally {
    loading.value = false
  }
}

async function runNow(item: AutomationItem): Promise<void> {
  if (!canRun.value || runningKey.value) return
  runningKey.value = item.key
  try {
    const result = await runAutomationNow(item.key)
    if (result.ok) {
      ElMessage.success(`已执行「${item.name}」`)
      await load()
    } else {
      ElMessage.warning(result.reason || `「${item.name}」执行失败`)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '执行失败')
  } finally {
    runningKey.value = ''
  }
}

function openManage(item: AutomationItem): void {
  void router.push(item.manage_route || '/tasks')
}

/** 从内置模板新建任务：写入 TasksView 的草稿键（sessionStorage），跳转后自动打开编辑器（M06） */
function createFromTemplate(template: AutomationTemplate): void {
  if (!canRun.value) return
  try {
    window.sessionStorage.setItem(
      'ad-agent:task-draft',
      JSON.stringify({
        name: template.name,
        question: template.question,
        frequency: template.frequency,
        time: template.time,
        weekday: template.weekday ?? 0,
      }),
    )
  } catch {
    /* sessionStorage 不可用时仍跳转任务页手动填写 */
  }
  void router.push('/tasks')
}

onMounted(() => {
  void load()
  observeAutoTabs()
  measureAutoTabs()
})
</script>

<template>
  <div class="settings-view automation-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>自动化与告警</h1>
          <p>定时任务、定时简报、目标风险与指标巡检集中管理；点击通知可直达对应对象。</p>
        </div>
        <div class="page-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        </div>
      </header>

      <div class="auto-toolbar">
        <div ref="autoTabsEl" class="mode-capsule auto-tabs" role="tablist" aria-label="自动化分组">
          <span
            class="mode-indicator"
            :class="{ ready: autoTabIndicator.ready, moving: autoTabPulse }"
            aria-hidden="true"
            :style="{
              width: `${autoTabIndicator.width}px`,
              height: `${autoTabIndicator.height}px`,
              transform: `translate(${autoTabIndicator.left}px, ${autoTabIndicator.top}px)`,
            }"
          ></span>
          <button
            v-for="option in TAB_OPTIONS"
            :key="option.value"
            type="button"
            class="mode-btn auto-tab"
            :class="{ active: activeTab === option.value }"
            role="tab"
            :aria-selected="activeTab === option.value"
            @click="selectTab(option.value)"
          >
            <span class="mode-btn-label">{{ option.label }}</span>
          </button>
        </div>
        <span v-if="!canRun" class="auto-readonly-hint">当前账号只读：可查看配置与状态，立即执行需管理员</span>
      </div>

      <el-alert
        v-if="error"
        class="auto-alert"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      >
        <el-button text type="primary" @click="load">重试</el-button>
      </el-alert>

      <div v-if="loading && !overview" class="auto-loading">正在加载自动化配置…</div>

      <template v-else-if="overview">
        <section v-for="group in groups" :key="group.key" class="auto-group">
          <div class="auto-group-head">
            <h2>{{ group.label }}</h2>
            <span class="muted">{{ group.items.length }} 项</span>
          </div>
          <p v-if="!group.items.length" class="auto-empty muted">该分组暂无配置。</p>
          <div v-else class="auto-grid">
            <article v-for="item in group.items" :key="item.key" class="auto-card" :class="item.last_status">
              <div class="auto-card-head">
                <el-icon :size="16" class="auto-card-icon"><Timer /></el-icon>
                <strong class="auto-card-name">{{ item.name }}</strong>
                <el-tag size="small" :type="statusTagType(item.last_status)" effect="light">
                  {{ item.enabled ? statusLabel(item.last_status) : '已停用' }}
                </el-tag>
              </div>
              <p class="auto-card-schedule">{{ item.schedule }}</p>
              <p class="auto-card-summary" :title="plainSummary(item.last_summary)">{{ plainSummary(item.last_summary) }}</p>
              <p class="auto-card-meta muted">
                上次运行 {{ formatTime(item.last_run_at) }}
                <template v-if="item.rule_count !== undefined">
                  · {{ item.enabled_rule_count || 0 }}/{{ item.rule_count }} 条规则启用
                </template>
              </p>
              <div class="auto-card-actions">
                <el-button
                  size="small"
                  :loading="runningKey === item.key"
                  :disabled="!canRun"
                  :title="canRun ? '立即执行一次' : '仅管理员可执行'"
                  :icon="VideoPlay"
                  @click="runNow(item)"
                >
                  立即执行
                </el-button>
                <el-button size="small" @click="openManage(item)">去管理</el-button>
              </div>
            </article>
          </div>

          <!-- 简报内置模板：收敛为定时任务的一种模板（M06） -->
          <div v-if="group.key === 'digest' && overview.templates.length" class="auto-templates">
            <h3 class="auto-templates-title">内置模板</h3>
            <div class="auto-template-list">
              <div v-for="template in overview.templates" :key="template.key" class="auto-template">
                <div class="auto-template-main">
                  <strong>{{ template.name }}</strong>
                  <span class="muted">{{ template.description }}</span>
                </div>
                <el-button
                  size="small"
                  :disabled="!canRun"
                  :title="canRun ? '用此模板新建定时任务' : '仅管理员可新建'"
                  @click="createFromTemplate(template)"
                >
                  用此模板新建
                </el-button>
              </div>
            </div>
          </div>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.auto-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.auto-tabs {
  margin-bottom: 14px;
}

.auto-readonly-hint {
  color: var(--muted);
  font-size: 12px;
}

.auto-alert {
  margin-bottom: 12px;
}

.auto-loading {
  padding: 24px;
  text-align: center;
  color: var(--muted);
}

.auto-group {
  margin-bottom: 20px;
}

.auto-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0 2px 10px;
}

.auto-group-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--text);
}

.auto-empty {
  margin: 8px 0;
  font-size: 13px;
}

.auto-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}

.auto-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  transition:
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.auto-card:hover {
  border-color: color-mix(in srgb, var(--brand) 35%, var(--border));
  box-shadow: var(--lift-shadow, 0 8px 20px rgba(31, 35, 40, 0.08));
}

.auto-card-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.auto-card-icon {
  color: var(--brand);
}

.auto-card-name {
  font-size: 14px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.auto-card-schedule {
  margin: 0;
  font-size: 12.5px;
  color: var(--text);
}

.auto-card-summary {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.auto-card-meta {
  margin: 0;
  font-size: 11.5px;
}

.auto-card-actions {
  display: flex;
  gap: 6px;
  margin-top: 4px;
}

.auto-templates {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px dashed var(--border);
}

.auto-templates-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}

.auto-template-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.auto-template {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
}

.auto-template-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  font-size: 12.5px;
}
</style>