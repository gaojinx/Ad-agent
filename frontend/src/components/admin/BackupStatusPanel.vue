<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  CircleCheck,
  CircleCloseFilled,
  DocumentChecked,
  Plus,
  Refresh,
  WarningFilled,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { createRestoreDrill, getBackupStatus, verifyBackupFile } from '@/api'
import type { BackupFileInfo, BackupStatus, BackupVerifyResult } from '@/api/types'
import AsyncState from '@/components/common/AsyncState.vue'

const status = ref<BackupStatus | null>(null)
const loading = ref(false)
const loaded = ref(false)
const errorText = ref('')
const verifying = ref('')
const verifyResult = ref<BackupVerifyResult | null>(null)
let loadSeq = 0

const drillVisible = ref(false)
const drillSaving = ref(false)
const drillError = ref('')
const drillForm = reactive<{
  backup_file: string
  result: 'success' | 'failed'
  duration_sec: number
  target_db: string
  stats_rows: number | null
  latest_date: string
  note: string
}>({
  backup_file: '',
  result: 'success',
  duration_sec: 0,
  target_db: 'ad_agent_drill',
  stats_rows: null,
  latest_date: '',
  note: '',
})

const levelTag = computed<{ type: 'success' | 'warning' | 'danger' | 'info'; label: string }>(() => {
  const level = status.value?.level
  if (level === 'ok') return { type: 'success', label: '备份正常' }
  if (level === 'danger') return { type: 'danger', label: '缺少备份' }
  if (level === 'warning') return { type: 'warning', label: '需要关注' }
  return { type: 'info', label: '检查中' }
})

const latestVerify = computed<BackupVerifyResult | null>(() => {
  const saved = status.value?.last_verify
  if (saved) return saved
  // 兼容旧响应没有 verifications 字段的情况
  const fresh = verifyResult.value
  if (fresh && status.value?.latest && fresh.filename === status.value.latest.name) return fresh
  return null
})

const bannerVerify = computed<BackupVerifyResult | null>(
  () => verifyResult.value ?? latestVerify.value,
)

const recentDrills = computed(() => (status.value?.drills.items ?? []).slice(0, 5))
const latestVerifyLoading = computed(
  () => Boolean(verifying.value && status.value?.latest && verifying.value === status.value.latest.name),
)
const dbNameValid = computed(() => /^[A-Za-z0-9_]{1,64}$/.test(drillForm.target_db.trim()))
const drillCanSubmit = computed(
  () => !drillSaving.value && Boolean(drillForm.backup_file) && dbNameValid.value,
)

function ageText(item: BackupFileInfo): string {
  if (item.age_days > 0) return `${item.age_days} 天前`
  if (item.age_hours >= 1) return `${Math.floor(item.age_hours)} 小时前`
  return '刚刚'
}

function verifyStateText(): string {
  if (!latestVerify.value) return '未校验'
  return latestVerify.value.ok ? '通过' : '未通过'
}

function rowVerified(item: BackupFileInfo): BackupVerifyResult | null {
  const record = status.value?.verifications?.[item.name]
  if (record) return record
  const fresh = verifyResult.value
  if (fresh && fresh.filename === item.name) return fresh
  return null
}

async function load(silent = false): Promise<void> {
  const seq = ++loadSeq
  if (!silent) loading.value = true
  errorText.value = ''
  try {
    const data = await getBackupStatus()
    if (seq !== loadSeq) return
    status.value = data
    loaded.value = true
  } catch (error) {
    if (seq !== loadSeq) return
    const message = error instanceof Error ? error.message : '备份状态加载失败'
    if (!silent || !status.value) {
      errorText.value = message
    } else {
      ElMessage.warning(`备份状态刷新失败：${message}`)
    }
  } finally {
    if (seq === loadSeq && !silent) loading.value = false
  }
}

function refresh(): void {
  void load().then(() => {
    if (!errorText.value) ElMessage.success('备份状态已刷新')
  })
}

async function runVerify(filename = ''): Promise<void> {
  const target = filename || status.value?.latest?.name || ''
  if (!target || verifying.value) return
  verifying.value = target
  try {
    const result = await verifyBackupFile(target)
    verifyResult.value = result
    if (result.ok) ElMessage.success('备份可读性校验通过')
    else ElMessage.warning('备份校验未通过，请查看校验结果')
    await load(true)
  } catch (error) {
    const message = error instanceof Error ? error.message : '备份校验失败'
    verifyResult.value = {
      ok: false,
      filename: target,
      size_bytes: 0,
      size_label: '',
      checked_at: '',
      full_scan: false,
      message,
    }
    ElMessage.error(message)
  } finally {
    verifying.value = ''
  }
}

function openDrillDialog(): void {
  const latest = status.value?.latest?.name || status.value?.backups?.[0]?.name || ''
  drillForm.backup_file = latest
  drillForm.result = 'success'
  drillForm.duration_sec = 0
  drillForm.target_db = 'ad_agent_drill'
  drillForm.stats_rows = null
  drillForm.latest_date = ''
  drillForm.note = ''
  drillError.value = ''
  drillVisible.value = true
}

async function submitDrill(): Promise<void> {
  if (drillSaving.value) return
  drillError.value = ''
  if (!drillForm.backup_file) {
    drillError.value = '请选择要登记的备份文件'
    return
  }
  if (!dbNameValid.value) {
    drillError.value = '目标库名只能包含字母、数字和下划线，最长 64 个字符'
    return
  }
  const duration = Number(drillForm.duration_sec) || 0
  if (duration < 0 || duration > 86400) {
    drillError.value = '恢复用时需在 0~86400 秒之间'
    return
  }
  drillSaving.value = true
  try {
    await createRestoreDrill({
      backup_file: drillForm.backup_file,
      result: drillForm.result,
      duration_sec: Math.round(duration),
      target_db: drillForm.target_db.trim(),
      note: drillForm.note.trim(),
      stats_rows:
        drillForm.stats_rows === null || drillForm.stats_rows === undefined
          ? null
          : Math.round(Number(drillForm.stats_rows)),
      latest_date: drillForm.latest_date || '',
    })
    ElMessage.success('恢复演练记录已保存')
    drillVisible.value = false
    await load(true)
  } catch (error) {
    drillError.value = error instanceof Error ? error.message : '保存失败，请稍后重试'
  } finally {
    drillSaving.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="backup-panel" aria-labelledby="backup-panel-title">
    <header class="backup-head">
      <div class="backup-head-copy">
        <div class="backup-title-row">
          <h2 id="backup-panel-title">备份与恢复演练</h2>
          <el-tag v-if="status" size="small" :type="levelTag.type" effect="light">
            {{ levelTag.label }}
          </el-tag>
        </div>
        <p>检查数据库备份是否新鲜、可读，并登记每月恢复演练结果；校验只读，不会覆盖数据库。</p>
      </div>
      <div class="backup-head-actions">
        <el-button :loading="loading" @click="refresh"><el-icon><Refresh /></el-icon>刷新</el-button>
        <el-button
          :loading="latestVerifyLoading"
          :disabled="!status?.latest || !!verifying"
          @click="runVerify()"
        >
          <el-icon><DocumentChecked /></el-icon>校验最新备份
        </el-button>
        <el-button
          type="primary"
          :icon="Plus"
          :disabled="!status?.backups?.length"
          title="登记一次恢复演练"
          @click="openDrillDialog"
        >
          记录演练
        </el-button>
      </div>
    </header>

    <AsyncState
      v-if="loading && !loaded"
      variant="loading"
      title="正在读取备份状态…"
    />
    <AsyncState
      v-else-if="errorText && !status"
      variant="error"
      title="备份状态加载失败"
      :description="errorText"
      @retry="load()"
    />
    <template v-else-if="status">
      <AsyncState
        v-if="errorText"
        inline
        variant="error"
        title="刷新备份状态失败，以下为上一次加载结果"
        :description="errorText"
        @retry="load()"
      />

      <div v-if="status.warnings.length" class="backup-warnings" :class="status.level" role="status">
        <el-icon :size="16" class="backup-warnings-icon"><WarningFilled /></el-icon>
        <div class="backup-warnings-body">
          <strong>{{ status.level === 'danger' ? '备份状态异常' : '备份状态需要关注' }}</strong>
          <ul>
            <li v-for="warning in status.warnings" :key="warning">{{ warning }}</li>
          </ul>
        </div>
      </div>

      <div class="backup-metrics">
        <div class="backup-metric">
          <span class="backup-metric-label">最新备份</span>
          <strong class="backup-metric-value">
            {{ status.latest ? ageText(status.latest) : '暂无备份' }}
          </strong>
          <span v-if="status.latest" class="backup-metric-sub" :title="status.latest.name">
            {{ status.latest.name }} · {{ status.latest.created_at }}
          </span>
          <span v-else class="backup-metric-sub">执行 make backup 生成</span>
        </div>
        <div class="backup-metric">
          <span class="backup-metric-label">备份数量</span>
          <strong class="backup-metric-value">{{ status.count }} 份</strong>
          <span class="backup-metric-sub">
            {{ status.total_size_label }}
            <template v-if="status.latest && status.latest.age_days > status.stale_days">
              · 最新备份已超过 {{ status.stale_days }} 天
            </template>
          </span>
        </div>
        <div class="backup-metric">
          <span class="backup-metric-label">上次校验</span>
          <strong
            class="backup-metric-value"
            :class="{ good: latestVerify?.ok, bad: latestVerify && !latestVerify.ok }"
          >
            {{ verifyStateText() }}
          </strong>
          <span v-if="latestVerify" class="backup-metric-sub" :title="latestVerify.filename">
            {{ latestVerify.checked_at || '刚刚' }} · {{ latestVerify.filename }}
          </span>
          <span v-else class="backup-metric-sub">点击「校验最新备份」检查可读性</span>
        </div>
        <div class="backup-metric">
          <span class="backup-metric-label">上次成功演练</span>
          <strong class="backup-metric-value">
            {{ status.drills.last_success_at || '暂无记录' }}
          </strong>
          <span class="backup-metric-sub">
            <template v-if="status.drills.days_since_last_success !== null">
              {{ status.drills.days_since_last_success }} 天前
            </template>
            <template v-else>建议每 {{ status.drills.interval_days }} 天一次</template>
            <template v-if="status.drills.overdue"> · 需要安排演练</template>
          </span>
        </div>
      </div>

      <div
        v-if="bannerVerify"
        class="backup-verify"
        :class="bannerVerify.ok ? 'ok' : 'bad'"
        role="status"
      >
        <el-icon :size="16">
          <CircleCheck v-if="bannerVerify.ok" />
          <CircleCloseFilled v-else />
        </el-icon>
        <div>
          <strong>{{ bannerVerify.ok ? '备份校验通过' : '备份校验未通过' }}</strong>
          <p>
            {{ bannerVerify.filename }} · {{ bannerVerify.checked_at || '刚刚' }} ·
            {{ bannerVerify.message }}
          </p>
        </div>
      </div>

      <div class="backup-grid">
        <section class="backup-card">
          <div class="backup-card-head">
            <div>
              <h3>最近备份</h3>
              <p :title="status.backup_dir">备份目录 {{ status.backup_dir }}</p>
            </div>
            <span class="backup-card-count">{{ status.count }} 份</span>
          </div>
          <div v-if="status.backups.length" class="backup-file-list">
            <div v-for="(item, index) in status.backups" :key="item.name" class="backup-file-row">
              <div class="backup-file-main">
                <div class="backup-file-name" :title="item.name">
                  <span class="backup-file-text">{{ item.name }}</span>
                  <el-tag v-if="index === 0" size="small" effect="plain" type="primary">最新</el-tag>
                  <el-tag
                    v-if="rowVerified(item)"
                    size="small"
                    effect="plain"
                    :type="rowVerified(item)?.ok ? 'success' : 'danger'"
                  >
                    {{ rowVerified(item)?.ok ? '已校验' : '校验失败' }}
                  </el-tag>
                </div>
                <span class="backup-file-meta">
                  {{ item.created_at }} · {{ item.size_label }} · {{ ageText(item) }}
                </span>
              </div>
              <el-button
                link
                type="primary"
                size="small"
                :loading="verifying === item.name"
                :disabled="!!verifying"
                @click="runVerify(item.name)"
              >
                校验
              </el-button>
            </div>
          </div>
          <p v-else class="backup-empty">
            还没有备份文件。请先执行 <code>make backup</code>，或在 Docker Compose 中启动 backup 服务。
          </p>
        </section>

        <section class="backup-card">
          <div class="backup-card-head">
            <div>
              <h3>恢复演练记录</h3>
              <p>共 {{ status.drills.total }} 次 · 建议每 {{ status.drills.interval_days }} 天演练一次</p>
            </div>
          </div>
          <div v-if="recentDrills.length" class="backup-drill-list">
            <article v-for="item in recentDrills" :key="item.id" class="backup-drill-item">
              <div class="backup-drill-top">
                <el-tag
                  size="small"
                  :type="item.result === 'success' ? 'success' : 'danger'"
                  effect="light"
                >
                  {{ item.result === 'success' ? '演练成功' : '演练失败' }}
                </el-tag>
                <span class="backup-drill-time">{{ item.created_at }}</span>
                <span v-if="item.operator_name" class="backup-drill-operator">
                  {{ item.operator_name }}
                </span>
              </div>
              <p class="backup-drill-file" :title="item.backup_file">{{ item.backup_file }}</p>
              <div class="backup-drill-meta">
                <span>用时 {{ item.duration_sec }} 秒</span>
                <span>目标库 {{ item.target_db }}</span>
                <span v-if="item.stats_rows !== null && item.stats_rows !== undefined">
                  ad_stat {{ Number(item.stats_rows).toLocaleString('zh-CN') }} 行
                </span>
                <span v-if="item.latest_date">数据截止 {{ item.latest_date }}</span>
              </div>
              <p v-if="item.note" class="backup-drill-note">{{ item.note }}</p>
            </article>
          </div>
          <p v-else class="backup-empty">
            还没有恢复演练记录。建议每月用最新备份恢复到演练库核对一次，并在这里登记结果。
          </p>
        </section>
      </div>

      <p class="backup-foot">
        状态生成于 {{ status.generated_at }} · 只读校验不解压恢复数据库；恢复步骤见《备份恢复演练》手册
      </p>
    </template>

    <el-dialog
      v-model="drillVisible"
      title="记录恢复演练"
      width="min(560px, calc(100vw - 32px))"
      append-to-body
      destroy-on-close
    >
      <div class="drill-dialog-body">
        <p class="backup-drill-tip">
          这里只登记演练结果，不会执行恢复操作。恢复命令示例：<code>python scripts/restore_db.py --latest --target-db ad_agent_drill --yes</code>。
        </p>
        <el-alert
          v-if="drillError"
          :title="drillError"
          type="error"
          :closable="false"
          show-icon
          class="backup-drill-error"
        />
        <el-form label-position="top" @submit.prevent="submitDrill">
          <el-form-item label="备份文件" required>
            <el-select v-model="drillForm.backup_file" placeholder="选择备份文件" style="width: 100%">
              <el-option
                v-for="item in status?.backups || []"
                :key="item.name"
                :label="`${item.name}（${item.size_label}）`"
                :value="item.name"
              />
            </el-select>
          </el-form-item>
          <div class="drill-form-grid">
            <el-form-item label="演练结果" required>
              <el-radio-group v-model="drillForm.result">
                <el-radio-button value="success">成功</el-radio-button>
                <el-radio-button value="failed">失败</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item label="恢复用时（秒）">
              <el-input-number
                v-model="drillForm.duration_sec"
                :min="0"
                :max="86400"
                controls-position="right"
                style="width: 100%"
              />
            </el-form-item>
            <el-form-item label="演练目标库">
              <el-input v-model="drillForm.target_db" placeholder="ad_agent_drill" maxlength="64" />
            </el-form-item>
            <el-form-item label="核对 ad_stat 行数（可选）">
              <el-input-number
                v-model="drillForm.stats_rows"
                :min="0"
                :max="100000000000"
                :controls="false"
                placeholder="例如 18960"
                style="width: 100%"
              />
            </el-form-item>
            <el-form-item label="数据最新日期（可选）">
              <el-date-picker
                v-model="drillForm.latest_date"
                type="date"
                value-format="YYYY-MM-DD"
                placeholder="选择日期"
                style="width: 100%"
              />
            </el-form-item>
          </div>
          <el-form-item label="备注 / 发现问题（可选）">
            <el-input
              v-model="drillForm.note"
              type="textarea"
              :rows="3"
              maxlength="500"
              show-word-limit
              placeholder="例如：行数一致，恢复耗时 42 秒，无缺失表"
            />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button :disabled="drillSaving" @click="drillVisible = false">取消</el-button>
        <el-button type="primary" :loading="drillSaving" :disabled="!drillCanSubmit" @click="submitDrill">
          保存记录
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.backup-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--border, var(--el-border-color-lighter));
  border-radius: 14px;
  background: var(--panel, transparent);
  min-width: 0;
}
.backup-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.backup-head-copy {
  min-width: 0;
}
.backup-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.backup-head h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--text, inherit);
}
.backup-head p {
  margin: 4px 0 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--muted, #6b7280);
}
.backup-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.backup-warnings {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--warning, #b7791f) 28%, transparent);
  border-radius: 10px;
  background: color-mix(in srgb, var(--warning, #b7791f) 9%, transparent);
  color: var(--warning, #b7791f);
  font-size: 12.5px;
  line-height: 1.55;
}
.backup-warnings.danger {
  border-color: color-mix(in srgb, var(--danger, #cf222e) 28%, transparent);
  background: color-mix(in srgb, var(--danger, #cf222e) 8%, transparent);
  color: var(--danger, #cf222e);
}
.backup-warnings-icon {
  flex: none;
  margin-top: 1px;
}
.backup-warnings-body {
  min-width: 0;
}
.backup-warnings-body ul {
  margin: 3px 0 0;
  padding-left: 16px;
}
.backup-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}
.backup-metric {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--border, var(--el-border-color-lighter));
  border-radius: 10px;
  background: var(--surface-2, var(--hover-bg, transparent));
}
.backup-metric-label {
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.backup-metric-value {
  font-size: 15px;
  font-weight: 650;
  color: var(--text, inherit);
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.backup-metric-value.good {
  color: var(--el-color-success, #2f9e44);
}
.backup-metric-value.bad {
  color: var(--danger, #cf222e);
}
.backup-metric-sub {
  font-size: 11.5px;
  color: var(--muted, #6b7280);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.backup-verify {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 12.5px;
  line-height: 1.5;
  border: 1px solid color-mix(in srgb, var(--el-color-success, #2f9e44) 28%, transparent);
  background: color-mix(in srgb, var(--el-color-success, #2f9e44) 8%, transparent);
  color: var(--el-color-success, #2f9e44);
}
.backup-verify.bad {
  border-color: color-mix(in srgb, var(--danger, #cf222e) 28%, transparent);
  background: color-mix(in srgb, var(--danger, #cf222e) 8%, transparent);
  color: var(--danger, #cf222e);
}
.backup-verify .el-icon {
  flex: none;
  margin-top: 2px;
}
.backup-verify p {
  margin: 2px 0 0;
  color: var(--text, inherit);
  overflow-wrap: anywhere;
}
.backup-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.backup-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--border, var(--el-border-color-lighter));
  border-radius: 12px;
  background: var(--surface-2, var(--hover-bg, transparent));
}
.backup-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.backup-card-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--text, inherit);
}
.backup-card-head p {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--muted, #6b7280);
  overflow-wrap: anywhere;
}
.backup-card-count {
  flex: none;
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.backup-file-list,
.backup-drill-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 300px;
  overflow-y: auto;
}
.backup-file-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 8px;
  border: 1px solid var(--border, var(--el-border-color-lighter));
  border-radius: 8px;
  background: var(--panel, transparent);
}
.backup-file-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}
.backup-file-name {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 12.5px;
  font-weight: 550;
  color: var(--text, inherit);
}
.backup-file-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.backup-file-meta {
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.backup-drill-item {
  padding: 9px 10px;
  border: 1px solid var(--border, var(--el-border-color-lighter));
  border-radius: 8px;
  background: var(--panel, transparent);
}
.backup-drill-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.backup-drill-time,
.backup-drill-operator {
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.backup-drill-operator::before {
  content: '·';
  margin-right: 8px;
}
.backup-drill-file {
  margin: 5px 0 0;
  font-size: 12px;
  font-weight: 550;
  color: var(--text, inherit);
  overflow-wrap: anywhere;
}
.backup-drill-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 3px;
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.backup-drill-note {
  margin: 5px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text, inherit);
  overflow-wrap: anywhere;
}
.backup-empty {
  margin: 4px 0;
  padding: 12px 10px;
  border: 1px dashed var(--border, var(--el-border-color-lighter));
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted, #6b7280);
}
.backup-empty code,
.backup-drill-tip code {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-2, var(--hover-bg, rgba(127, 127, 127, 0.12)));
  font-size: 11.5px;
}
.backup-foot {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted, #6b7280);
}
.drill-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.backup-drill-tip {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--muted, #6b7280);
  overflow-wrap: anywhere;
}
.backup-drill-error {
  margin: 0;
}
.drill-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 12px;
}

@media (max-width: 720px) {
  .backup-panel {
    padding: 12px;
  }
  .backup-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .backup-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 480px) {
  .backup-head-actions {
    width: 100%;
  }
  .backup-head-actions :deep(.el-button) {
    flex: 1;
    min-height: 34px;
    margin-left: 0;
  }
  .drill-form-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .backup-panel * {
    transition: none !important;
  }
}
</style>