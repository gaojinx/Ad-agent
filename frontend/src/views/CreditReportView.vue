<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { DataAnalysis, Refresh } from '@element-plus/icons-vue'

import { getCreditSummary } from '@/api/auth'
import { ApiError } from '@/api/http'
import type { CreditMonthlySummary } from '@/api/types'
import AsyncState from '@/components/common/AsyncState.vue'
import { useAuthStore } from '@/stores/auth'
import { formatCredits, formatTokens } from '@/utils/credits'

const authStore = useAuthStore()

function currentMonth(): string {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

const month = ref(currentMonth())
const summary = ref<CreditMonthlySummary | null>(null)
const loading = ref(false)
const settled = ref(false)
const errorText = ref('')
let loadSeq = 0

const canView = computed(() => !authStore.authEnabled || authStore.isSuperAdmin)
const byModel = computed(() => summary.value?.by_model ?? [])
const byUser = computed(() => summary.value?.by_user ?? [])
const totalSpent = computed(() => Number(summary.value?.spent_tokens ?? 0))
const totalCalls = computed(() => {
  if (summary.value?.calls !== undefined) return summary.value.calls
  return byModel.value.reduce((sum, item) => sum + item.count, 0)
})

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return error instanceof Error ? error.message : '月度报表加载失败'
}

async function load(): Promise<void> {
  if (!canView.value) return
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const result = await getCreditSummary(month.value)
    if (seq !== loadSeq) return
    summary.value = result
  } catch (error) {
    if (seq !== loadSeq) return
    summary.value = null
    errorText.value = messageOf(error)
  } finally {
    if (seq === loadSeq) {
      loading.value = false
      settled.value = true
    }
  }
}

function sharePercent(spentTokens: number): number {
  if (totalSpent.value <= 0) return 0
  return Math.max(0, Math.min(100, (spentTokens / totalSpent.value) * 100))
}

function shareText(spentTokens: number): string {
  const value = sharePercent(spentTokens)
  return `${value >= 10 ? value.toFixed(1) : value.toFixed(2)}%`
}

function weightText(value?: number): string {
  const num = Number(value ?? 0)
  return num > 0 ? `×${num.toFixed(2)}` : '—'
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="settings-view" v-loading="loading && Boolean(summary)">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>月度积分报表</h1>
          <p>按自然月汇总 AI 计费用量，按模型拆分调用次数、Token 与积分消耗（100 万 tokens = 100 积分）。</p>
        </div>
        <div class="page-actions report-actions">
          <el-date-picker
            v-model="month"
            type="month"
            value-format="YYYY-MM"
            format="YYYY 年 MM 月"
            :clearable="false"
            placeholder="选择月份"
            class="report-month"
            @change="load"
          />
          <el-button :loading="loading" @click="load"><el-icon><Refresh /></el-icon>刷新</el-button>
        </div>
      </header>

      <div v-if="!canView" class="report-guard" role="status">
        <strong>仅超级管理员可查看全站月度报表</strong>
        <span>普通账号可以在「个人设置 → 账号与积分」查看本人当月用量。</span>
      </div>

      <template v-else>
        <div v-if="!settled || (loading && !summary)" class="list-panel">
          <AsyncState variant="loading" title="正在汇总月度积分数据…" />
        </div>
        <div v-else-if="!summary && errorText" class="list-panel">
          <AsyncState
            variant="error"
            title="月度积分报表加载失败"
            :description="errorText"
            @retry="load"
          />
        </div>
        <template v-else-if="summary">
          <AsyncState
            v-if="errorText"
            inline
            variant="error"
            title="刷新失败，显示的是上一次加载的报表"
            :description="errorText"
            @retry="load"
          />
          <section class="report-cards" aria-label="月度汇总">
          <article class="report-card primary">
            <span class="card-label">本月消耗积分</span>
            <strong class="card-value">{{ formatCredits(summary?.spent_credits ?? 0) }}</strong>
            <span class="card-sub">约 {{ formatTokens(summary?.spent_tokens ?? 0) }} 计费 tokens</span>
          </article>
          <article class="report-card">
            <span class="card-label">调用次数</span>
            <strong class="card-value">{{ totalCalls.toLocaleString('zh-CN') }}</strong>
            <span class="card-sub">含对话、视觉解析与后台系统调用</span>
          </article>
          <article class="report-card">
            <span class="card-label">覆盖模型</span>
            <strong class="card-value">{{ byModel.length }}</strong>
            <span class="card-sub">{{ byModel[0]?.model ? `消耗最高：${byModel[0].model}` : '暂无模型记录' }}</span>
          </article>
          <article class="report-card">
            <span class="card-label">输入 / 输出 tokens</span>
            <strong class="card-value compact">
              {{ formatTokens(summary?.prompt_tokens ?? 0) }} / {{ formatTokens(summary?.completion_tokens ?? 0) }}
            </strong>
            <span class="card-sub">扣费 tokens 已按模型权重折算</span>
          </article>
        </section>

        <section class="report-section">
          <div class="section-head">
            <div class="section-title">
              <el-icon><DataAnalysis /></el-icon>
              <h2>按模型拆分</h2>
            </div>
            <span class="section-note">{{ summary?.month || month }} 全站汇总</span>
          </div>

          <el-table v-if="byModel.length" :data="byModel" class="report-table" row-key="model" size="default">
            <el-table-column prop="model" label="模型" min-width="170">
              <template #default="{ row }">
                <span class="model-name">{{ row.model }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="count" label="调用次数" width="100" align="right">
              <template #default="{ row }">{{ Number(row.count).toLocaleString('zh-CN') }}</template>
            </el-table-column>
            <el-table-column label="输入 tokens" width="130" align="right">
              <template #default="{ row }">{{ formatTokens(row.prompt_tokens) }}</template>
            </el-table-column>
            <el-table-column label="输出 tokens" width="130" align="right">
              <template #default="{ row }">{{ formatTokens(row.completion_tokens) }}</template>
            </el-table-column>
            <el-table-column label="计费 tokens" width="130" align="right">
              <template #default="{ row }">
                <span class="mono-strong">{{ Number(row.spent_tokens).toLocaleString('zh-CN') }}</span>
              </template>
            </el-table-column>
            <el-table-column label="消耗积分" width="110" align="right">
              <template #default="{ row }">
                <span class="credit-strong">{{ formatCredits(row.spent_credits) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="平均权重" width="100" align="right">
              <template #default="{ row }">{{ weightText(row.avg_weight) }}</template>
            </el-table-column>
            <el-table-column label="占比" min-width="180">
              <template #default="{ row }">
                <div class="share-cell">
                  <div class="share-track" aria-hidden="true">
                    <span class="share-fill" :style="{ width: `${sharePercent(row.spent_tokens)}%` }" />
                  </div>
                  <span class="share-value">{{ shareText(row.spent_tokens) }}</span>
                </div>
              </template>
            </el-table-column>
          </el-table>
          <AsyncState
            v-else
            variant="empty"
            compact
            :title="`${summary?.month || month} 暂无积分消耗记录`"
            description="产生 AI 对话、图片解析或后台自动沉淀后，这里会按模型自动汇总。"
          />
        </section>

        <section v-if="byUser.length" class="report-section">
          <div class="section-head">
            <div class="section-title">
              <el-icon><DataAnalysis /></el-icon>
              <h2>用户消耗排行</h2>
            </div>
            <span class="section-note">按扣费 tokens 倒序 · 最多 20 名</span>
          </div>
          <el-table :data="byUser" class="report-table" row-key="user_id" size="default">
            <el-table-column type="index" label="#" width="56" />
            <el-table-column label="用户" min-width="160">
              <template #default="{ row }">
                <span class="model-name">{{ row.username || row.user_id }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="count" label="调用次数" width="100" align="right">
              <template #default="{ row }">{{ Number(row.count).toLocaleString('zh-CN') }}</template>
            </el-table-column>
            <el-table-column label="输入 / 输出 tokens" min-width="160" align="right">
              <template #default="{ row }">
                {{ formatTokens(row.prompt_tokens) }} / {{ formatTokens(row.completion_tokens) }}
              </template>
            </el-table-column>
            <el-table-column label="计费 tokens" width="150" align="right">
              <template #default="{ row }">
                <span class="mono-strong">{{ Number(row.spent_tokens).toLocaleString('zh-CN') }}</span>
              </template>
            </el-table-column>
            <el-table-column label="消耗积分" width="120" align="right">
              <template #default="{ row }">
                <span class="credit-strong">{{ formatCredits(row.spent_credits) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="占比" min-width="170">
              <template #default="{ row }">
                <div class="share-cell">
                  <div class="share-track" aria-hidden="true">
                    <span class="share-fill" :style="{ width: `${sharePercent(row.spent_tokens)}%` }" />
                  </div>
                  <span class="share-value">{{ shareText(row.spent_tokens) }}</span>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </section>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
.report-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.report-month {
  width: 170px;
}

.report-guard {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.report-guard strong {
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.report-cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.report-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  min-width: 0;
}

.report-card.primary {
  border-color: color-mix(in srgb, var(--el-color-primary) 35%, var(--border));
  background:
    linear-gradient(135deg, color-mix(in srgb, var(--el-color-primary) 10%, transparent), transparent 65%),
    var(--panel);
}

.card-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.card-value {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.15;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.card-value.compact {
  font-size: 18px;
  line-height: 1.5;
  padding: 2px 0;
}

.report-card.primary .card-value {
  color: var(--el-color-primary);
}

.card-sub {
  font-size: 11px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);
}

.report-section {
  margin-bottom: 16px;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text);
}

.section-title h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
}

.section-note {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.report-table {
  width: 100%;
  border-radius: 10px;
  overflow: hidden;
}

.model-name {
  font-weight: 550;
  word-break: break-word;
}

.mono-strong {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.credit-strong {
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  color: var(--el-color-primary);
}

.share-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.share-track {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: var(--border-muted);
  overflow: hidden;
}

.share-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--el-color-primary);
  transition: width 0.3s ease;
}

.share-value {
  flex: none;
  width: 48px;
  text-align: right;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--el-text-color-secondary);
}

@media (max-width: 1080px) {
  .report-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .report-actions {
    flex-wrap: wrap;
  }

  .report-cards {
    grid-template-columns: 1fr;
  }

  .section-head {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>