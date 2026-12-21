<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'

import { Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { getAdminOpsOverview } from '@/api/chat'
import type { AdminOpsOverview } from '@/api/types'
import BackupStatusPanel from '@/components/admin/BackupStatusPanel.vue'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'

const days = ref(7)
const rangeCapsuleEl = ref<HTMLElement | null>(null)
const {
  indicator: rangeIndicator,
  pulse: rangePulse,
  measure: measureRangeIndicator,
  pulseIndicator: pulseRangeIndicator,
  observe: observeRangeCapsule,
} = useCapsuleIndicator(rangeCapsuleEl, '.ops-range .mode-btn.active')
const loading = ref(false)
const errorText = ref('')
const data = ref<AdminOpsOverview | null>(null)
let loadSeq = 0

const maxDailyTokens = computed(() =>
  Math.max(1, ...(data.value?.daily ?? []).map((item) => item.tokens)),
)
const maxFollowupLabelCount = computed(() =>
  Math.max(1, ...(data.value?.followups?.top_labels ?? []).map((item) => item.count)),
)

function pctText(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${Math.round(value * 1000) / 10}%`
}

function intText(value: number | null | undefined): string {
  return Number(value || 0).toLocaleString('zh-CN')
}

function creditsText(value: number | null | undefined): string {
  const num = Number(value || 0)
  if (!num) return '0'
  return num >= 100 ? Math.round(num).toLocaleString('zh-CN') : (Math.round(num * 100) / 100).toLocaleString('zh-CN')
}

function msText(value: number | null | undefined): string {
  const ms = Number(value || 0)
  if (!ms) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`
}

function shortDate(value: string): string {
  return value ? value.slice(5) : '—'
}

function roleLabel(role: string): string {
  if (role === 'super_admin') return '超级管理员'
  if (role === 'admin') return '管理员'
  if (role === 'local') return '本机'
  return '普通用户'
}

function roleTagType(role: string): 'danger' | 'warning' | 'info' {
  if (role === 'super_admin') return 'danger'
  if (role === 'admin') return 'warning'
  return 'info'
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const result = await getAdminOpsOverview(days.value)
    if (seq !== loadSeq) return
    data.value = result
  } catch (error) {
    if (seq !== loadSeq) return
    errorText.value = error instanceof Error ? error.message : '运营看板加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function setDays(value: number): void {
  if (days.value === value) return
  days.value = value
  nextTick(() => {
    measureRangeIndicator()
    pulseRangeIndicator()
  })
  void load()
}

function refresh(): void {
  void load().then(() => {
    if (!errorText.value) ElMessage.success('运营数据已刷新')
  })
}

onMounted(() => {
  void load()
  nextTick(() => {
    measureRangeIndicator()
    observeRangeCapsule()
    document.fonts?.ready.then(() => measureRangeIndicator()).catch(() => {})
  })
})
</script>

<template>
  <div class="ops-page">
    <div class="ops-inner">
      <header class="ops-head">
        <div>
          <h1>运营看板</h1>
          <p>按账号与模型查看积分消耗、Token 用量、活跃会话和点踩率，定位成本与质量问题</p>
        </div>
        <div class="ops-head-actions">
          <div ref="rangeCapsuleEl" class="mode-capsule ops-range" role="tablist" aria-label="统计范围">
            <span
              class="mode-indicator"
              :class="{ ready: rangeIndicator.ready, moving: rangePulse }"
              aria-hidden="true"
              :style="{
                width: `${rangeIndicator.width}px`,
                height: `${rangeIndicator.height}px`,
                transform: `translate(${rangeIndicator.left}px, ${rangeIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in [7, 14, 30]"
              :key="item"
              type="button"
              role="tab"
              class="mode-btn"
              :class="{ active: days === item }"
              :aria-selected="days === item"
              @click="setDays(item)"
            >
              <span class="mode-btn-label">近 {{ item }} 天</span>
            </button>
          </div>
          <el-button :loading="loading" @click="refresh"><el-icon><Refresh /></el-icon>刷新</el-button>
        </div>
      </header>

      <div v-if="errorText" class="ops-error" role="alert">
        <span>{{ errorText }}</span>
        <el-button size="small" :loading="loading" @click="load">重试</el-button>
      </div>

      <template v-if="data">
        <div v-if="!data.credits_available || !data.feedback_available || !data.followups_available" class="ops-warn">
          {{ !data.credits_available ? '积分流水暂时读取失败，积分消耗显示为 0；' : '' }}
          {{ !data.feedback_available ? '反馈数据暂时读取失败，点踩率可能不完整；' : '' }}
          {{ !data.followups_available ? '追问点击日志暂时读取失败，追问点击显示为 0；' : '' }}
          其余数据正常展示。
        </div>

        <section class="ops-metrics" :class="{ muted: loading }">
          <div class="ops-metric">
            <span class="ops-metric-label">活跃用户</span>
            <strong class="ops-metric-value">{{ data.summary.active_users }}</strong>
            <span class="ops-metric-sub">近 {{ data.days }} 天有提问或消耗</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">活跃会话</span>
            <strong class="ops-metric-value">{{ data.summary.active_sessions }}</strong>
            <span class="ops-metric-sub">按会话去重</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">回答轮次</span>
            <strong class="ops-metric-value">{{ intText(data.summary.turns) }}</strong>
            <span class="ops-metric-sub">平均每轮 {{ msText(data.summary.avg_latency_ms) }}</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">积分消耗</span>
            <strong class="ops-metric-value accent">{{ creditsText(data.summary.credits_spent) }}</strong>
            <span class="ops-metric-sub">{{ intText(data.summary.credit_calls) }} 次扣费</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">Token 用量</span>
            <strong class="ops-metric-value">{{ intText(data.summary.tokens) }}</strong>
            <span class="ops-metric-sub">{{ data.summary.model_count }} 个模型在用</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">点踩率</span>
            <strong class="ops-metric-value" :class="{ danger: (data.summary.bad_rate ?? 0) > 0.15 }">
              {{ pctText(data.summary.bad_rate) }}
            </strong>
            <span class="ops-metric-sub">好评 {{ data.summary.good }} · 点踩 {{ data.summary.bad }}</span>
          </div>
          <div class="ops-metric">
            <span class="ops-metric-label">追问点击</span>
            <strong class="ops-metric-value">{{ intText(data.summary.followup_clicks) }}</strong>
            <span class="ops-metric-sub">
              <template v-if="data.summary.followup_per_turn !== null && data.summary.followup_per_turn !== undefined">
                每轮 {{ Number(data.summary.followup_per_turn).toFixed(2) }} 次
              </template>
              <template v-else>还没有点击</template>
              <template v-if="data.followups.top_labels.length">
                · 热门 {{ data.followups.top_labels[0].label }}
              </template>
            </span>
          </div>
        </section>

        <section class="ops-card">
          <div class="ops-card-head">
            <div>
              <h2>按用户统计</h2>
              <p>按积分消耗从高到低排序，最多展示 100 个账号</p>
            </div>
          </div>
          <div v-if="data.users.length" class="ops-table-wrap">
            <table class="ops-table">
              <thead>
                <tr>
                  <th>用户</th>
                  <th class="num">回答轮次</th>
                  <th class="num">活跃会话</th>
                  <th class="num">消耗积分</th>
                  <th class="num">Token 用量</th>
                  <th class="num">追问点击</th>
                  <th class="num">点踩率</th>
                  <th class="num">平均耗时</th>
                  <th class="num">最近活跃</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in data.users" :key="row.user_id || row.username">
                  <td>
                    <div class="ops-user-cell">
                      <span class="ops-avatar" :class="row.role">{{ row.username.slice(0, 1).toUpperCase() }}</span>
                      <span class="ops-username" :title="row.username">{{ row.username }}</span>
                      <el-tag size="small" :type="roleTagType(row.role)" effect="plain">
                        {{ roleLabel(row.role) }}
                      </el-tag>
                    </div>
                  </td>
                  <td class="num">{{ intText(row.turns) }}</td>
                  <td class="num">{{ intText(row.active_sessions) }}</td>
                  <td class="num strong">{{ creditsText(row.credits_spent) }}</td>
                  <td class="num">{{ intText(row.tokens) }}</td>
                  <td class="num">{{ intText(row.followup_clicks) }}</td>
                  <td class="num" :class="{ danger: (row.bad_rate ?? 0) > 0.2 }">
                    {{ pctText(row.bad_rate) }}
                    <span v-if="row.good + row.bad" class="ops-cell-sub">（{{ row.bad }}/{{ row.good + row.bad }}）</span>
                  </td>
                  <td class="num">{{ msText(row.avg_latency_ms) }}</td>
                  <td class="num muted">{{ row.last_active || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="ops-empty">近 {{ data.days }} 天还没有用户使用记录</p>
        </section>

        <div class="ops-grid">
          <section class="ops-card">
            <div class="ops-card-head">
              <div>
                <h2>按模型统计</h2>
                <p>看哪个模型消耗 Token 与积分最多、耗时多长</p>
              </div>
            </div>
            <div v-if="data.models.length" class="ops-model-list">
              <div v-for="model in data.models" :key="model.model" class="ops-model-item">
                <div class="ops-model-top">
                  <span class="ops-model-name" :title="model.model">{{ model.model }}</span>
                  <span class="ops-model-tokens">{{ intText(model.tokens) }} Token</span>
                </div>
                <div class="ops-model-bar">
                  <i :style="{ width: `${Math.max(3, model.token_share * 100)}%` }" />
                </div>
                <div class="ops-model-meta">
                  <span>{{ intText(model.turns) }} 轮 · {{ pctText(model.token_share) }} 占比</span>
                  <span>消耗 {{ creditsText(model.credits_spent) }} 积分</span>
                  <span>平均 {{ msText(model.avg_latency_ms) }}</span>
                </div>
              </div>
            </div>
            <p v-else class="ops-empty">还没有模型调用记录</p>
          </section>

          <section class="ops-card">
            <div class="ops-card-head">
              <div>
                <h2>每日趋势</h2>
                <p>近 {{ data.days }} 天每日回答轮次、Token 与积分消耗</p>
              </div>
            </div>
            <div class="ops-daily-list">
              <div v-for="item in data.daily" :key="item.date" class="ops-daily-row">
                <span class="ops-daily-date">{{ shortDate(item.date) }}</span>
                <div class="ops-daily-bar">
                  <i :style="{ width: `${Math.max(item.tokens ? 4 : 0, (item.tokens / maxDailyTokens) * 100)}%` }" />
                </div>
                <span class="ops-daily-meta">
                  {{ intText(item.turns) }} 轮 · {{ intText(item.tokens) }} Token · {{ creditsText(item.credits_spent) }} 积分<template v-if="item.followup_clicks"> · 追问 {{ item.followup_clicks }} 次</template>
                </span>
              </div>
            </div>
          </section>
        </div>

        <section class="ops-card">
          <div class="ops-card-head">
            <div>
              <h2>追问推荐点击</h2>
              <p>用户在回答下方点击推荐追问的统计，点击越多的标签会优先展示</p>
            </div>
            <span class="ops-followup-total">共 {{ intText(data.followups.clicks) }} 次点击</span>
          </div>
          <div
            v-if="data.followups.top_labels.length || data.followups.top_questions.length"
            class="ops-followup-grid"
          >
            <div v-if="data.followups.top_labels.length" class="ops-followup-block">
              <h3>热门追问标签</h3>
              <div class="ops-followup-list">
                <div v-for="item in data.followups.top_labels" :key="item.label" class="ops-followup-row">
                  <span class="ops-followup-label" :title="item.label">{{ item.label || '未命名' }}</span>
                  <div class="ops-followup-bar">
                    <i :style="{ width: `${Math.max(4, (item.count / maxFollowupLabelCount) * 100)}%` }" />
                  </div>
                  <span class="ops-followup-count">{{ item.count }} 次 · {{ pctText(item.share) }}</span>
                </div>
              </div>
            </div>
            <div v-if="data.followups.top_questions.length" class="ops-followup-block">
              <h3>热门追问问题</h3>
              <ol class="ops-followup-questions">
                <li v-for="item in data.followups.top_questions" :key="item.question">
                  <span :title="item.question">{{ item.question }}</span>
                  <em>{{ item.count }} 次</em>
                </li>
              </ol>
            </div>
          </div>
          <p v-else class="ops-empty">近 {{ data.days }} 天还没有用户点击推荐追问</p>
        </section>

        <p class="ops-foot">
          统计时间 {{ data.generated_at }} · 数据来自运行轨迹、积分流水、反馈记录与追问点击日志 · 超级管理员查看全站，管理员查看所属组织
        </p>
      </template>

      <div v-else-if="loading" class="ops-loading">正在汇总运营数据…</div>

      <BackupStatusPanel />
    </div>
  </div>
</template>

<style scoped>
.ops-page {
  min-height: 100%;
  padding: 24px 28px 40px;
  background: var(--app-bg, transparent);
}
.ops-inner {
  max-width: 1120px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.ops-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.ops-head h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  color: var(--text, inherit);
}
.ops-head p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--muted, #6b7280);
}
.ops-head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ops-range {
  flex: none;
}
.ops-error,
.ops-warn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 13px;
}
.ops-error {
  border: 1px solid rgba(207, 34, 46, 0.25);
  background: rgba(207, 34, 46, 0.06);
  color: #cf222e;
}
.ops-warn {
  border: 1px solid rgba(183, 121, 31, 0.25);
  background: rgba(183, 121, 31, 0.08);
  color: #b7791f;
}
.ops-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(148px, 1fr));
  gap: 10px;
}
.ops-metrics.muted {
  opacity: 0.65;
}
.ops-metric {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 14px 16px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 14px;
  background: var(--panel, transparent);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
  min-width: 0;
  transition:
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.ops-metric:hover {
  transform: translateY(-4px);
  box-shadow: 0 14px 30px rgba(31, 35, 40, 0.12);
}
.ops-metric-label {
  font-size: 12px;
  color: var(--muted, #6b7280);
}
.ops-metric-value {
  font-size: 20px;
  line-height: 1.25;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ops-metric-value.accent {
  color: var(--el-color-primary, #409eff);
}
.ops-metric-value.danger {
  color: #cf222e;
}
.ops-metric-sub {
  font-size: 11px;
  color: var(--muted, #6b7280);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ops-card {
  padding: 20px 22px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 14px;
  background: var(--panel, transparent);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
  min-width: 0;
  transition:
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.ops-card:hover {
  transform: translateY(-4px);
  box-shadow: 0 14px 30px rgba(31, 35, 40, 0.12);
}
.ops-card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 16px;
}
.ops-card-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}
.ops-card-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted, #6b7280);
}
.ops-table-wrap {
  overflow-x: auto;
}
.ops-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  min-width: 760px;
}
.ops-table th {
  padding: 8px 10px;
  text-align: left;
  font-weight: 500;
  color: var(--muted, #6b7280);
  border-bottom: 1px solid var(--border, #e5e7eb);
  white-space: nowrap;
}
.ops-table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--border, rgba(127, 127, 127, 0.12));
  vertical-align: middle;
  white-space: nowrap;
}
.ops-table tbody tr:last-child td {
  border-bottom: 0;
}
.ops-table tbody tr:hover {
  background: rgba(127, 127, 127, 0.04);
}
.ops-table .num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.ops-table .strong {
  font-weight: 600;
}
.ops-table .danger {
  color: #cf222e;
}
.ops-table .muted {
  color: var(--muted, #6b7280);
}
.ops-cell-sub {
  font-size: 11px;
  color: var(--muted, #6b7280);
}
.ops-user-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 170px;
}
.ops-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  font-size: 11px;
  font-weight: 600;
  color: #fff;
  background: #6b7280;
  flex: none;
}
.ops-avatar.admin {
  background: #b7791f;
}
.ops-avatar.super_admin {
  background: #cf222e;
}
.ops-username {
  font-weight: 500;
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ops-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.ops-model-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ops-model-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ops-model-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
}
.ops-model-name {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ops-model-tokens {
  color: var(--muted, #6b7280);
  font-variant-numeric: tabular-nums;
  flex: none;
}
.ops-model-bar {
  height: 7px;
  border-radius: 999px;
  background: rgba(64, 158, 255, 0.1);
  overflow: hidden;
}
.ops-model-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #7cc0ff, #409eff);
  transition: width 0.3s ease;
}
.ops-model-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.ops-daily-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  max-height: 320px;
  overflow-y: auto;
}
.ops-daily-row {
  display: grid;
  grid-template-columns: 44px 1fr;
  grid-template-areas:
    'date bar'
    'date meta';
  gap: 2px 8px;
  align-items: center;
  font-size: 12px;
}
.ops-daily-date {
  grid-area: date;
  color: var(--muted, #6b7280);
  font-variant-numeric: tabular-nums;
}
.ops-daily-bar {
  grid-area: bar;
  height: 6px;
  border-radius: 999px;
  background: rgba(127, 127, 127, 0.1);
  overflow: hidden;
}
.ops-daily-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #8fd19e, #1a7f37);
  transition: width 0.3s ease;
}
.ops-daily-meta {
  grid-area: meta;
  font-size: 11px;
  color: var(--muted, #6b7280);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ops-empty,
.ops-loading {
  margin: 0;
  padding: 24px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--muted, #6b7280);
}
.ops-followup-total {
  font-size: 12px;
  color: var(--muted, #6b7280);
  white-space: nowrap;
}
.ops-followup-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr);
  gap: 20px;
}
.ops-followup-block h3 {
  margin: 0 0 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted, #6b7280);
}
.ops-followup-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ops-followup-row {
  display: grid;
  grid-template-columns: 96px 1fr auto;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.ops-followup-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text, inherit);
}
.ops-followup-bar {
  height: 7px;
  border-radius: 999px;
  background: rgba(64, 158, 255, 0.1);
  overflow: hidden;
}
.ops-followup-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #7cc0ff, #409eff);
}
.ops-followup-count {
  font-size: 11px;
  color: var(--muted, #6b7280);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ops-followup-questions {
  margin: 0;
  padding-left: 18px;
  display: grid;
  gap: 6px;
  font-size: 12px;
  color: var(--text, inherit);
}
.ops-followup-questions li {
  line-height: 1.5;
}
.ops-followup-questions li span {
  display: inline-block;
  max-width: calc(100% - 48px);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}
.ops-followup-questions li em {
  margin-left: 6px;
  font-style: normal;
  font-size: 11px;
  color: var(--muted, #6b7280);
}
.ops-foot {
  margin: 2px 2px 0;
  font-size: 11px;
  color: var(--muted, #6b7280);
}
@media (max-width: 1000px) {
  .ops-metrics {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .ops-grid {
    grid-template-columns: 1fr;
  }
  .ops-followup-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 640px) {
  .ops-page {
    padding: 16px 14px 28px;
  }
  .ops-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ops-head-actions {
    width: 100%;
    justify-content: space-between;
  }
}
</style>