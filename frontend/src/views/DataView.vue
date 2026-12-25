<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

import { Delete, Download, Key, RefreshLeft, Remove } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute } from 'vue-router'

import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

import { getSessionTurns, getSettings, testNotifyWebhook, updateSettings } from '@/api'
import { clearMemories, deleteMemory, listMemories } from '@/api/chat'
import {
  createCorrectionRule,
  deleteCorrectionRule,
  listCorrectionRules,
  updateCorrectionRule,
} from '@/api/corrections'
import { getApiToken, setApiToken } from '@/api/http'
import type {
  CorrectionNodeOption,
  CorrectionRuleItem,
  MemoryItem,
  SettingsUpdate,
} from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { turnsToMessages, useChatStore } from '@/stores/chat'

const route = useRoute()
const authStore = useAuthStore()
const chatStore = useChatStore()

const messageCount = computed(() => chatStore.messages.length)
const noticeCount = computed(() => chatStore.notices.length)
const restoring = ref(false)

const memories = ref<MemoryItem[]>([])
const memoryLoading = ref(false)
const memoryDeleting = ref('')
const memoryClearing = ref(false)

function kindLabel(kind: string): string {
  return { preference: '偏好', profile: '画像', instruction: '习惯', fact: '事实' }[kind] ?? '记忆'
}

function formatTime(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

async function loadMemories(): Promise<void> {
  memoryLoading.value = true
  try {
    memories.value = (await listMemories()).items
  } catch {
    memories.value = []
  } finally {
    memoryLoading.value = false
  }
}

async function removeMemory(item: MemoryItem): Promise<void> {
  if (!(await confirmAction(`删除这条长期记忆？\n“${item.content}”`))) return
  memoryDeleting.value = item.id
  try {
    await deleteMemory(item.id)
    memories.value = memories.value.filter((entry) => entry.id !== item.id)
    ElMessage.success('记忆已删除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  } finally {
    memoryDeleting.value = ''
  }
}

async function clearAllMemories(): Promise<void> {
  if (!(await confirmAction(`清空当前用户的 ${memories.value.length} 条长期记忆？此操作不可恢复。`))) return
  memoryClearing.value = true
  try {
    const count = await clearMemories()
    memories.value = []
    ElMessage.success(`已清空 ${count} 条记忆`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清空失败')
  } finally {
    memoryClearing.value = false
  }
}

/* ---------- 纠错规则（自动沉淀 + 手动维护） ---------- */
const FALLBACK_CORRECTION_NODES: CorrectionNodeOption[] = [
  { value: 'all', label: '全部节点' },
  { value: 'understand', label: '问题理解' },
  { value: 'gen_sql', label: '取数生成' },
  { value: 'gen_report', label: '报告回答' },
  { value: 'general_answer', label: '通用问答' },
  { value: 'config_answer', label: '配置指引' },
]

const correctionRules = ref<CorrectionRuleItem[]>([])
const correctionNodes = ref<CorrectionNodeOption[]>([...FALLBACK_CORRECTION_NODES])
const canManageGlobalCorrection = ref(false)
const correctionLoading = ref(false)
const correctionSaving = ref(false)
const correctionAction = ref('')
const correctionDialogOpen = ref(false)
const editingCorrectionId = ref('')
const correctionForm = reactive({
  trigger: '',
  wrong_behavior: '',
  correct_behavior: '',
  examples: '',
  target_node: 'all',
  priority: 50,
  scope: 'user' as 'user' | 'global',
})

async function loadCorrections(notifyError = false): Promise<void> {
  if (correctionLoading.value) return
  correctionLoading.value = true
  try {
    const result = await listCorrectionRules()
    correctionRules.value = result.items
    canManageGlobalCorrection.value = result.can_manage_global
    if (result.nodes.length) correctionNodes.value = result.nodes
  } catch (error) {
    correctionRules.value = []
    if (notifyError) {
      ElMessage.error(error instanceof Error ? error.message : '纠错规则加载失败')
    }
  } finally {
    correctionLoading.value = false
  }
}

function replaceCorrection(updated: CorrectionRuleItem): void {
  const index = correctionRules.value.findIndex((item) => item.id === updated.id)
  if (index >= 0) {
    correctionRules.value.splice(index, 1, updated)
  } else {
    correctionRules.value.unshift(updated)
  }
}

function openCreateCorrection(): void {
  if (correctionLoading.value || correctionSaving.value || correctionAction.value) return
  editingCorrectionId.value = ''
  Object.assign(correctionForm, {
    trigger: '',
    wrong_behavior: '',
    correct_behavior: '',
    examples: '',
    target_node: 'all',
    priority: 50,
    scope: 'user',
  })
  correctionDialogOpen.value = true
}

function openEditCorrection(item: CorrectionRuleItem): void {
  if (!item.editable || correctionLoading.value || correctionSaving.value || correctionAction.value) return
  editingCorrectionId.value = item.id
  Object.assign(correctionForm, {
    trigger: item.trigger,
    wrong_behavior: item.wrong_behavior,
    correct_behavior: item.correct_behavior,
    examples: item.examples || '',
    target_node: item.target_node || 'all',
    priority: Number(item.priority ?? 50),
    scope: item.scope === 'global' ? 'global' : 'user',
  })
  correctionDialogOpen.value = true
}

async function saveCorrection(): Promise<void> {
  if (correctionSaving.value || correctionAction.value) return
  const correctBehavior = correctionForm.correct_behavior.trim()
  if (correctBehavior.length < 2) {
    ElMessage.warning('请填写正确做法（至少 2 个字）')
    return
  }
  const targetNode = correctionForm.target_node || 'all'
  if (!correctionNodes.value.some((node) => node.value === targetNode)) {
    ElMessage.warning('请选择有效的执行节点')
    return
  }
  correctionSaving.value = true
  try {
    const payload = {
      trigger: correctionForm.trigger.trim(),
      wrong_behavior: correctionForm.wrong_behavior.trim(),
      correct_behavior: correctBehavior,
      examples: correctionForm.examples.trim(),
      target_node: targetNode,
      priority: Number(correctionForm.priority ?? 50),
    }
    if (editingCorrectionId.value) {
      const updated = await updateCorrectionRule(editingCorrectionId.value, payload)
      replaceCorrection(updated)
      ElMessage.success('纠错规则已更新')
    } else {
      const created = await createCorrectionRule({
        ...payload,
        scope: canManageGlobalCorrection.value ? correctionForm.scope : 'user',
      })
      replaceCorrection(created)
      ElMessage.success(created.scope === 'global' ? '全局纠错规则已添加' : '纠错规则已添加')
    }
    correctionDialogOpen.value = false
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    correctionSaving.value = false
  }
}

async function toggleCorrection(item: CorrectionRuleItem): Promise<void> {
  if (!item.editable || correctionAction.value) return
  const actionKey = `toggle:${item.id}`
  correctionAction.value = actionKey
  try {
    const updated = await updateCorrectionRule(item.id, { enabled: !item.enabled })
    replaceCorrection(updated)
    ElMessage.success(updated.enabled ? '纠错规则已启用' : '纠错规则已停用')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '操作失败')
  } finally {
    correctionAction.value = ''
  }
}

async function removeCorrection(item: CorrectionRuleItem): Promise<void> {
  if (!item.editable || correctionAction.value) return
  const actionKey = `delete:${item.id}`
  correctionAction.value = actionKey
  try {
    if (!(await confirmAction(`删除这条纠错规则？\n“${item.correct_behavior}”`))) return
    await deleteCorrectionRule(item.id)
    correctionRules.value = correctionRules.value.filter((entry) => entry.id !== item.id)
    ElMessage.success('纠错规则已删除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  } finally {
    correctionAction.value = ''
  }
}

function scrollToNotifyPanel(): void {
  if (route.hash !== '#notify-push') return
  void nextTick(() => {
    window.setTimeout(() => {
      document.getElementById('notify-push')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 80)
  })
}

watch(() => route.hash, scrollToNotifyPanel)

onMounted(() => {
  void loadMemories()
  void loadCorrections()
  void loadNotifySettings()
  scrollToNotifyPanel()
})

/* 通知推送：站内通知写库后同步推一份到 webhook（企业微信/飞书/钉钉/通用） */
const notifyUrl = ref('')
const notifyMasked = ref('')
const notifyConfigured = ref(false)
const notifyEnabled = ref(true)
const notifyPlatform = ref('')
const notifySaving = ref(false)
const notifyTesting = ref(false)
const notifyToggling = ref(false)

const PLATFORM_LABEL: Record<string, string> = {
  wecom: '企业微信',
  feishu: '飞书',
  dingtalk: '钉钉',
  generic: '通用 webhook',
}

const platformLabel = computed(() => PLATFORM_LABEL[notifyPlatform.value] ?? '通用 webhook')
const notifyDirty = computed(() => notifyUrl.value.trim().length > 0)

function applyNotifySettings(payload: {
  masked?: string
  configured?: boolean
  enabled?: boolean
  platform?: string
}): void {
  notifyMasked.value = payload.masked ?? ''
  notifyConfigured.value = Boolean(payload.configured)
  notifyEnabled.value = payload.enabled !== false
  notifyPlatform.value = payload.platform ?? ''
}

/* IM 双向机器人配置 */
const imEnabled = ref(false)
const imToken = ref('')
const imTokenMasked = ref('')
const imTokenConfigured = ref(false)
const imReplyUrl = ref('')
const imReplyMasked = ref('')
const imReplyConfigured = ref(false)
const imAllowedUsers = ref('')
const imAccountUsername = ref('')
const imSaving = ref(false)
const imTokenSaving = ref(false)
const imReplySaving = ref(false)
const imBaseline = ref({ enabled: false, allowedUsers: '', accountUsername: '' })

function applyImSettings(settings: {
  im_bot_enabled?: boolean
  im_bot_verify_token_masked?: string
  im_bot_verify_token_configured?: boolean
  im_bot_reply_webhook_masked?: string
  im_bot_reply_webhook_configured?: boolean
  im_bot_allowed_users?: string
  im_bot_account_username?: string
}): void {
  imEnabled.value = Boolean(settings.im_bot_enabled)
  imTokenMasked.value = settings.im_bot_verify_token_masked ?? ''
  imTokenConfigured.value = Boolean(settings.im_bot_verify_token_configured)
  imReplyMasked.value = settings.im_bot_reply_webhook_masked ?? ''
  imReplyConfigured.value = Boolean(settings.im_bot_reply_webhook_configured)
  imAllowedUsers.value = settings.im_bot_allowed_users ?? ''
  imAccountUsername.value = settings.im_bot_account_username ?? ''
  imToken.value = ''
  imReplyUrl.value = ''
  imBaseline.value = {
    enabled: imEnabled.value,
    allowedUsers: imAllowedUsers.value.trim(),
    accountUsername: imAccountUsername.value.trim(),
  }
}

const imDirty = computed(
  () =>
    imEnabled.value !== imBaseline.value.enabled ||
    imAllowedUsers.value.trim() !== imBaseline.value.allowedUsers ||
    imAccountUsername.value.trim() !== imBaseline.value.accountUsername ||
    imToken.value.trim().length > 0 ||
    imReplyUrl.value.trim().length > 0,
)

useUnsavedGuard({
  scope: 'data',
  label: '通知推送 / IM 机器人配置',
  isDirty: () => notifyDirty.value || imDirty.value,
})

async function saveImBot(): Promise<void> {
  if (imSaving.value) return
  imSaving.value = true
  try {
    const payload: SettingsUpdate = {
      im_bot_enabled: imEnabled.value,
      im_bot_allowed_users: imAllowedUsers.value.trim(),
      im_bot_account_username: imAccountUsername.value.trim(),
    }
    if (imToken.value.trim()) payload.im_bot_verify_token = imToken.value.trim()
    if (imReplyUrl.value.trim()) payload.im_bot_reply_webhook = imReplyUrl.value.trim()
    const settings = await updateSettings(payload)
    applyImSettings(settings)
    ElMessage.success('IM 双向机器人配置已保存')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存 IM 机器人配置失败')
  } finally {
    imSaving.value = false
  }
}

function applyImTokenState(settings: {
  im_bot_verify_token_masked?: string
  im_bot_verify_token_configured?: boolean
}): void {
  imTokenMasked.value = settings.im_bot_verify_token_masked ?? ''
  imTokenConfigured.value = Boolean(settings.im_bot_verify_token_configured)
}

function applyImReplyState(settings: {
  im_bot_reply_webhook_masked?: string
  im_bot_reply_webhook_configured?: boolean
}): void {
  imReplyMasked.value = settings.im_bot_reply_webhook_masked ?? ''
  imReplyConfigured.value = Boolean(settings.im_bot_reply_webhook_configured)
}

async function saveImToken(): Promise<void> {
  const token = imToken.value.trim()
  if (!token) {
    ElMessage.info('请输入校验令牌；如需清除已保存令牌请点「清除」')
    return
  }
  if (imTokenSaving.value) return
  imTokenSaving.value = true
  try {
    const settings = await updateSettings({ im_bot_verify_token: token })
    applyImTokenState(settings)
    imToken.value = ''
    ElMessage.success('校验令牌已保存，重新输入可替换')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存校验令牌失败')
  } finally {
    imTokenSaving.value = false
  }
}

async function saveImReply(): Promise<void> {
  const url = imReplyUrl.value.trim()
  if (!url) {
    ElMessage.info('请输入回复 Webhook 地址；如需清除已保存地址请点「清除」')
    return
  }
  if (imReplySaving.value) return
  imReplySaving.value = true
  try {
    const settings = await updateSettings({ im_bot_reply_webhook: url })
    applyImReplyState(settings)
    imReplyUrl.value = ''
    ElMessage.success('回复 Webhook 已保存，重新输入可替换')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存回复 Webhook 失败')
  } finally {
    imReplySaving.value = false
  }
}

async function clearImToken(): Promise<void> {
  if (!(await confirmAction('清除已保存的 IM 机器人校验令牌？清空后任意来源都可通过校验，请确认已有其他访问控制。'))) return
  imTokenSaving.value = true
  try {
    const settings = await updateSettings({ im_bot_verify_token: '-' })
    applyImTokenState(settings)
    imToken.value = ''
    ElMessage.success('IM 机器人校验令牌已清除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清除失败')
  } finally {
    imTokenSaving.value = false
  }
}

async function clearImReply(): Promise<void> {
  if (!(await confirmAction('清除已保存的 IM 回复 Webhook？清除后机器人只在回调响应里返回文字，不主动发回群里。'))) return
  imReplySaving.value = true
  try {
    const settings = await updateSettings({ im_bot_reply_webhook: '-' })
    applyImReplyState(settings)
    imReplyUrl.value = ''
    ElMessage.success('IM 回复 Webhook 已清除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清除失败')
  } finally {
    imReplySaving.value = false
  }
}

async function loadNotifySettings(): Promise<void> {
  try {
    const settings = await getSettings()
    applyNotifySettings({
      masked: settings.notify_webhook_masked,
      configured: settings.notify_webhook_configured,
      enabled: settings.notify_webhook_enabled,
      platform: settings.notify_webhook_platform,
    })
    applyImSettings(settings)
  } catch {
    // 设置接口不可用时不阻塞页面
  }
}

async function toggleNotifyEnabled(value: string | number | boolean): Promise<void> {
  const enabled = Boolean(value)
  // el-switch 的 v-model 会先改绑定值，再触发 change，因此旧值一定是 !enabled
  const previous = !enabled
  notifyToggling.value = true
  try {
    const settings = await updateSettings({ notify_webhook_enabled: enabled })
    if (settings.notify_webhook_enabled !== enabled) {
      throw new Error('通知推送开关未生效，请重启后端服务加载最新代码后重试')
    }
    applyNotifySettings({
      masked: settings.notify_webhook_masked,
      configured: settings.notify_webhook_configured,
      enabled: settings.notify_webhook_enabled,
      platform: settings.notify_webhook_platform,
    })
    ElMessage.success(
      enabled ? '通知推送已开启' : '通知推送已关闭，站内通知仍会正常记录',
    )
  } catch (error) {
    notifyEnabled.value = previous
    ElMessage.error(error instanceof Error ? error.message : '切换通知推送开关失败')
  } finally {
    notifyToggling.value = false
  }
}

async function saveNotify(): Promise<void> {
  const url = notifyUrl.value.trim()
  if (!url) {
    ElMessage.info('请输入 webhook 地址；如需清除已保存地址请点「清除」')
    return
  }
  notifySaving.value = true
  try {
    const settings = await updateSettings({ notify_webhook_url: url })
    applyNotifySettings({
      masked: settings.notify_webhook_masked,
      configured: settings.notify_webhook_configured,
      enabled: settings.notify_webhook_enabled,
      platform: settings.notify_webhook_platform,
    })
    // 保存后不回显明文，输入框清空
    notifyUrl.value = ''
    ElMessage.success('通知推送地址已保存')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    notifySaving.value = false
  }
}

async function testNotify(): Promise<void> {
  notifyTesting.value = true
  try {
    const result = await testNotifyWebhook({ url: notifyUrl.value.trim() })
    if (result.ok) {
      const label = PLATFORM_LABEL[result.platform] ?? '通用 webhook'
      ElMessage.success(`测试消息已发送（${label}），请到群里确认`)
    } else {
      ElMessage.error(`推送失败：${result.message || '未知错误'}`)
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '测试推送失败')
  } finally {
    notifyTesting.value = false
  }
}

async function clearNotify(): Promise<void> {
  if (!(await confirmAction('清除已保存的通知推送地址？清除后站内通知不再外发。'))) return
  notifySaving.value = true
  try {
    const settings = await updateSettings({ notify_webhook_url: '-' })
    applyNotifySettings({
      masked: settings.notify_webhook_masked,
      configured: settings.notify_webhook_configured,
      enabled: settings.notify_webhook_enabled,
      platform: settings.notify_webhook_platform,
    })
    notifyUrl.value = ''
    ElMessage.success('已清除通知推送地址')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清除失败')
  } finally {
    notifySaving.value = false
  }
}

const localKeys = ['ad-agent:settings', 'ad-agent:settings-token', 'ad-agent:api-token']
const sessionKeys = ['ad-agent:settings-token', 'ad-agent:api-token']

// 账号体系开启时登录态由 HttpOnly Cookie 承载，不需要也不应再填 API_TOKEN
const hasApiToken = computed(() => !authStore.authEnabled && Boolean(getApiToken()))

/** 单机模式开启 API_TOKEN 鉴权时填写访问令牌；仅存当前标签页，关闭即清 */
async function editApiToken(): Promise<void> {
  if (authStore.authEnabled) {
    ElMessage.info('已启用账号登录，接口会自动校验登录态，无需单独配置 API 访问令牌')
    return
  }
  try {
    const { value } = await ElMessageBox.prompt(
      '后端环境变量 API_TOKEN 非空时，问数等接口需要携带访问令牌。令牌仅保存在当前标签页，留空提交可清除。',
      hasApiToken.value ? '更新访问令牌（已配置）' : '配置访问令牌（未配置）',
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputType: 'password',
        inputPlaceholder: '粘贴令牌，留空表示清除',
      },
    )
    setApiToken(value?.trim() ?? '')
    ElMessage.success(value?.trim() ? '访问令牌已保存，后续请求自动携带' : '已清除访问令牌')
  } catch {
    /* 用户取消 */
  }
}

async function confirmAction(message: string): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, '确认操作', {
      confirmButtonText: '确认',
      cancelButtonText: '取消',
      type: 'warning',
    })
    return true
  } catch {
    return false
  }
}

async function restoreFromServer(): Promise<void> {
  if (!chatStore.sessionId) return
  restoring.value = true
  try {
    const { turns } = await getSessionTurns(chatStore.sessionId, 50)
    if (!turns.length) {
      ElMessage.info('服务端暂无当前会话的轮次记录')
      return
    }
    if (!(await confirmAction(`已从服务端取到 ${turns.length} 轮记录，将替换当前会话的本地消息展示。`))) {
      return
    }
    chatStore.messages.splice(0, chatStore.messages.length, ...turnsToMessages(chatStore.sessionId, turns))
    ElMessage.success(`已恢复 ${turns.length} 轮服务端记录`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '恢复失败，请稍后重试')
  } finally {
    restoring.value = false
  }
}

async function clearConversation(): Promise<void> {
  if (!(await confirmAction('将重置当前对话为空白会话，历史对话仍保留在侧边栏与回收站。'))) return
  chatStore.newConversation()
  ElMessage.success('当前对话已清空')
}

async function clearNotices(): Promise<void> {
  if (!(await confirmAction(`将清空 ${noticeCount.value} 条通知记录。`))) return
  chatStore.clearNotices()
  ElMessage.success('通知已清空')
}

async function clearLocalSettings(): Promise<void> {
  if (!(await confirmAction('将清除当前浏览器标签页保存的模型设置与访问令牌（不影响数据库和后端配置）。'))) return
  for (const key of localKeys) window.localStorage.removeItem(key)
  for (const key of sessionKeys) window.sessionStorage.removeItem(key)
  ElMessage.success('本地设置缓存已清除')
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>数据管理</h1>
          <p>清空类操作不可恢复。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">浏览器本地数据</el-tag>
        </div>
      </header>

      <section id="notify-push" class="memory-panel notify-panel">
        <div class="memory-head">
          <div>
            <h2>通知推送</h2>
            <p>站内通知写库后同步外发到 webhook；关闭开关后仅停止外发，站内通知照常记录。</p>
          </div>
          <div class="memory-actions">
            <el-tag
              size="small"
              effect="light"
              type="warning"
              class="dirty-tag"
              :class="{ show: notifyDirty }"
            >
              未保存
            </el-tag>
            <el-tag
              v-if="notifyConfigured"
              size="small"
              effect="plain"
              :type="notifyEnabled ? 'success' : 'info'"
            >
              {{ platformLabel }} · {{ notifyEnabled ? '已配置' : '已关闭' }}
            </el-tag>
            <el-tag v-else size="small" effect="plain">未配置</el-tag>
            <el-switch
              v-model="notifyEnabled"
              active-text="启用"
              inactive-text="停用"
              :loading="notifyToggling"
              :disabled="notifySaving"
              title="关闭后保留 webhook 地址，仅停止自动外发"
              @change="toggleNotifyEnabled"
            />
          </div>
        </div>

        <div class="notify-form">
          <el-input
            v-model="notifyUrl"
            class="notify-input"
            :placeholder="
              notifyConfigured
                ? `已保存：${notifyMasked}（留空不修改，重新填写可覆盖）`
                : 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...'
            "
            clearable
          />
          <el-button size="small" :loading="notifySaving" @click="saveNotify">
            保存
          </el-button>
          <el-button size="small" :loading="notifyTesting" @click="testNotify">
            测试推送
          </el-button>
          <el-button
            v-if="notifyConfigured"
            size="small"
            type="danger"
            plain
            :loading="notifySaving"
            @click="clearNotify"
          >
            清除
          </el-button>
        </div>

        <p class="notify-hint">
          企业微信 / 飞书 / 钉钉群机器人填地址即可，其它平台按通用 JSON 接收。开关立即生效，关闭后配置仍保留，测试推送不受开关影响。
        </p>

        <div class="im-bot-section">
          <div class="im-bot-head">
            <div>
              <h3>
                IM 双向机器人
                <el-tag v-if="imDirty" size="small" effect="light" type="warning" class="im-unsaved-tag">
                  未保存
                </el-tag>
              </h3>
              <p class="notify-hint">
                配置回调后，群里 @机器人 提问会走完整数据分析 Agent 链路并回复结果。
              </p>
            </div>
            <el-switch v-model="imEnabled" active-text="启用" inactive-text="停用" />
          </div>
          <div class="im-bot-grid">
            <el-form-item label="校验令牌（可选）">
              <div class="im-field-row">
                <el-input
                  v-model="imToken"
                  :placeholder="
                    imTokenConfigured
                      ? `已保存：${imTokenMasked}（留空不修改，重新填写可覆盖）`
                      : '回调请求中的 token / X-Im-Token，留空不校验'
                  "
                  clearable
                  @keyup.enter="saveImToken"
                />
                <el-button size="small" :loading="imTokenSaving" @click="saveImToken">
                  保存
                </el-button>
                <el-button
                  v-if="imTokenConfigured"
                  size="small"
                  type="danger"
                  plain
                  :loading="imTokenSaving"
                  @click="clearImToken"
                >
                  清除
                </el-button>
              </div>
            </el-form-item>
            <el-form-item label="回复 Webhook（可选）">
              <div class="im-field-row">
                <el-input
                  v-model="imReplyUrl"
                  :placeholder="
                    imReplyConfigured
                      ? `已保存：${imReplyMasked}（留空不修改，重新填写可覆盖）`
                      : '飞书/钉钉/企微群机器人地址，用于把回答发回群里'
                  "
                  clearable
                  @keyup.enter="saveImReply"
                />
                <el-button size="small" :loading="imReplySaving" @click="saveImReply">
                  保存
                </el-button>
                <el-button
                  v-if="imReplyConfigured"
                  size="small"
                  type="danger"
                  plain
                  :loading="imReplySaving"
                  @click="clearImReply"
                >
                  清除
                </el-button>
              </div>
            </el-form-item>
            <el-form-item label="外部用户白名单（逗号分隔，留空不限制）">
              <el-input v-model="imAllowedUsers" placeholder="例如：ou_xxx,ou_yyy" clearable />
            </el-form-item>
            <el-form-item label="内部调用账号（用户名，留空用第一个启用中的超级管理员）">
              <el-input v-model="imAccountUsername" placeholder="例如：admin" clearable />
            </el-form-item>
          </div>
          <p class="notify-hint">
            回调地址：<code>/im/webhook/generic</code>（通用 JSON）、<code>/im/webhook/feishu</code>（飞书事件订阅）、
            <code>/im/webhook/dingtalk</code>（钉钉机器人）、<code>/im/webhook/wecom</code>（企业微信 JSON）。
          </p>
          <el-button size="small" type="primary" :loading="imSaving" @click="saveImBot">
            保存 IM 机器人配置
          </el-button>
        </div>
      </section>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head manage-head">
            <span>项目</span>
            <span>说明</span>
            <span>操作</span>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Download /></el-icon>
                从服务器恢复本会话
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              本地保留最近 20 条，可从服务端补齐最近 50 轮。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button size="small" :loading="restoring" :disabled="!chatStore.sessionId" @click="restoreFromServer">
                恢复
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Delete /></el-icon>
                清空当前对话
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              当前 {{ messageCount }} 条消息；仅重置当前会话。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button type="danger" plain size="small" :disabled="!messageCount" @click="clearConversation">
                清空
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Remove /></el-icon>
                清空通知记录
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              当前 {{ noticeCount }} 条通知。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button type="danger" plain size="small" :disabled="!noticeCount" @click="clearNotices">
                清空
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Key /></el-icon>
                API 访问令牌
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              {{ authStore.authEnabled ? '已启用账号登录，由登录态自动鉴权，无需配置。' : hasApiToken ? '已配置，问数请求自动携带（关闭标签页后清除）。' : '未配置；后端启用 API_TOKEN 鉴权时问数会 401。' }}
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button size="small" :disabled="authStore.authEnabled" @click="editApiToken">
                {{ authStore.authEnabled ? '已由登录态鉴权' : hasApiToken ? '更新' : '配置' }}
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><RefreshLeft /></el-icon>
                清除本地设置缓存
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              移除浏览器保存的模型设置与访问令牌。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button size="small" @click="clearLocalSettings">清除</el-button>
            </div>
          </div>
        </div>
      </div>

      <section class="memory-panel">
        <div class="memory-head">
          <div>
            <h2>长期记忆</h2>
            <p>按相关度和时效召回，可单条删除或全部清空。</p>
          </div>
          <div class="memory-actions">
            <el-button size="small" :loading="memoryLoading" @click="loadMemories">刷新</el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="memoryClearing"
              :disabled="!memories.length"
              @click="clearAllMemories"
            >
              清空全部
            </el-button>
          </div>
        </div>
        <div v-loading="memoryLoading" class="memory-list">
          <div v-if="!memories.length" class="memory-empty">
            暂无记忆，聊天中说“记住……”会自动沉淀。
          </div>
          <div v-for="item in memories" :key="item.id" class="memory-row">
            <div class="memory-body">
              <p>{{ item.content }}</p>
              <span>
                {{ kindLabel(item.kind) }} · 重要度 {{ item.importance.toFixed(2) }} ·
                更新于 {{ formatTime(item.updated_at || item.created_at) }}
              </span>
            </div>
            <el-button
              text
              type="danger"
              :loading="memoryDeleting === item.id"
              @click="removeMemory(item)"
            >
              删除
            </el-button>
          </div>
        </div>
      </section>

      <section class="memory-panel correction-panel">
        <div class="memory-head">
          <div>
            <h2>纠错规则</h2>
            <p>
              聊天中指出“刚才错了，应该……”或点击回答下方「纠错」按钮都会沉淀规则；后续按执行节点注入，避免重复犯错。
            </p>
          </div>
          <div class="memory-actions">
            <el-button
              size="small"
              type="primary"
              :disabled="correctionLoading || correctionSaving || Boolean(correctionAction)"
              @click="openCreateCorrection"
            >
              新增规则
            </el-button>
            <el-button
              size="small"
              :loading="correctionLoading"
              :disabled="Boolean(correctionAction)"
              @click="loadCorrections(true)"
            >
              刷新
            </el-button>
          </div>
        </div>
        <div v-loading="correctionLoading" class="memory-list correction-list">
          <div v-if="!correctionRules.length" class="memory-empty">
            暂无纠错规则，聊天中说“刚才错了，应该……”或“以后不要……”会自动记录，也可以点「新增规则」。
          </div>
          <div
            v-for="item in correctionRules"
            :key="item.id"
            class="memory-row correction-row"
            :class="{ 'correction-row-disabled': !item.enabled }"
          >
            <div class="memory-body correction-body">
              <div class="correction-title">
                <span class="correction-correct">{{ item.correct_behavior }}</span>
                <el-tag size="small" effect="plain">{{ item.target_node_label }}</el-tag>
                <el-tag v-if="item.scope === 'global'" size="small" type="warning" effect="plain">
                  全局
                </el-tag>
                <el-tag v-if="!item.enabled" size="small" type="info" effect="plain">已停用</el-tag>
              </div>
              <p v-if="item.trigger" class="correction-detail">场景：{{ item.trigger }}</p>
              <p v-if="item.wrong_behavior" class="correction-detail">避免：{{ item.wrong_behavior }}</p>
              <p
                v-if="item.examples && item.examples !== item.trigger"
                class="correction-detail correction-example"
              >
                原话：{{ item.examples }}
              </p>
              <span class="correction-meta">
                {{ item.source === 'manual' ? '手动添加' : '自动沉淀' }} ·
                {{ item.hit_count > 0 ? `命中 ${item.hit_count} 次` : '尚未命中' }} ·
                优先级 {{ item.priority }} ·
                更新于 {{ formatTime(item.updated_at || item.created_at) }}
              </span>
            </div>
            <div class="correction-actions">
              <template v-if="item.editable">
                <el-button
                  text
                  :loading="correctionAction === 'toggle:' + item.id"
                  :disabled="Boolean(correctionAction) && correctionAction !== 'toggle:' + item.id"
                  @click="toggleCorrection(item)"
                >
                  {{ item.enabled ? '停用' : '启用' }}
                </el-button>
                <el-button
                  text
                  :disabled="Boolean(correctionAction)"
                  @click="openEditCorrection(item)"
                >
                  编辑
                </el-button>
                <el-button
                  text
                  type="danger"
                  :loading="correctionAction === 'delete:' + item.id"
                  :disabled="Boolean(correctionAction) && correctionAction !== 'delete:' + item.id"
                  @click="removeCorrection(item)"
                >
                  删除
                </el-button>
              </template>
              <el-tag v-else size="small" type="info" effect="plain">只读</el-tag>
            </div>
          </div>
        </div>
      </section>

      <el-dialog
        v-model="correctionDialogOpen"
        :title="editingCorrectionId ? '编辑纠错规则' : '新增纠错规则'"
        width="min(560px, 92vw)"
        append-to-body
        :close-on-click-modal="!correctionSaving"
      >
        <el-form label-position="top" class="correction-form" @submit.prevent>
          <el-form-item label="适用场景 / 触发条件">
            <el-input
              v-model="correctionForm.trigger"
              placeholder="例如：点击「3天」切换时间范围时"
              maxlength="300"
              show-word-limit
              clearable
            />
          </el-form-item>
          <el-form-item label="作用节点">
            <el-select v-model="correctionForm.target_node" class="correction-select">
              <el-option
                v-for="node in correctionNodes"
                :key="node.value"
                :label="node.label"
                :value="node.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item
            v-if="!editingCorrectionId && canManageGlobalCorrection"
            label="生效范围"
          >
            <el-select v-model="correctionForm.scope" class="correction-select">
              <el-option label="仅自己使用" value="user" />
              <el-option label="全局生效（所有用户）" value="global" />
            </el-select>
          </el-form-item>
          <el-form-item label="优先级（0-100，越高越优先）">
            <el-input-number
              v-model="correctionForm.priority"
              :min="0"
              :max="100"
              :step="5"
              controls-position="right"
            />
          </el-form-item>
          <el-form-item label="错误做法">
            <el-input
              v-model="correctionForm.wrong_behavior"
              type="textarea"
              :rows="2"
              placeholder="AI 之前哪里做错了，例如：点击「3天」后仍按 7 天查询"
              maxlength="500"
              show-word-limit
            />
          </el-form-item>
          <el-form-item label="正确做法" required>
            <el-input
              v-model="correctionForm.correct_behavior"
              type="textarea"
              :rows="3"
              placeholder="以后应该怎么做，例如：点击「3天」时输入框同步改为近 3 天，并按 3 天统计"
              maxlength="500"
              show-word-limit
            />
          </el-form-item>
          <el-form-item label="示例原话（可选）">
            <el-input
              v-model="correctionForm.examples"
              type="textarea"
              :rows="2"
              placeholder="例如：刚才回答错了，应该看 7 天"
              maxlength="800"
              show-word-limit
            />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button :disabled="correctionSaving" @click="correctionDialogOpen = false">取消</el-button>
          <el-button
            type="primary"
            :loading="correctionSaving"
            :disabled="Boolean(correctionAction)"
            @click="saveCorrection"
          >
            保存
          </el-button>
        </template>
      </el-dialog>
    </div>
  </div>
</template>

<style scoped>
.memory-panel {
  margin-top: 16px;
  padding: 18px 20px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  background: var(--el-bg-color);
}

.memory-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.memory-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.memory-head p {
  margin: 6px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.6;
}

.memory-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-shrink: 0;
  flex-wrap: wrap;
}

.memory-list {
  margin-top: 14px;
  min-height: 48px;
}

.memory-empty {
  padding: 18px 4px;
  color: var(--el-text-color-placeholder);
  font-size: 13px;
}

.memory-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 4px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.memory-row:first-of-type {
  border-top: 0;
}

.memory-body {
  min-width: 0;
}

.memory-body p {
  margin: 0;
  color: var(--el-text-color-primary);
  font-size: 13px;
  line-height: 1.6;
  word-break: break-word;
}

.memory-body span {
  display: block;
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

/* 纠错规则：沿用长期记忆面板样式，补充场景/错误/正确做法层级 */
.correction-row {
  align-items: flex-start;
}

.correction-body {
  flex: 1;
  min-width: 0;
}

.correction-title {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.correction-correct {
  flex: 1 1 220px;
  min-width: 0;
  color: var(--el-text-color-primary);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.6;
  word-break: break-word;
}

.correction-detail {
  margin: 6px 0 0;
  color: var(--el-text-color-secondary);
  font-size: 12.5px;
  line-height: 1.55;
  word-break: break-word;
}

.correction-example {
  color: var(--el-text-color-placeholder);
}

.correction-meta {
  display: block;
  margin-top: 6px;
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}

.correction-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-shrink: 0;
  flex-wrap: wrap;
  gap: 4px;
}

.correction-row-disabled .correction-correct {
  opacity: 0.62;
}

.correction-select {
  width: 100%;
}

.correction-form :deep(.el-form-item) {
  margin-bottom: 14px;
}

/* 通知推送：正向配置区块，放在列表上方 */
.notify-panel {
  margin-top: 0;
  scroll-margin-top: 84px;
}

.notify-form {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  flex-wrap: wrap;
}

.notify-input {
  flex: 1;
  min-width: 260px;
}

.notify-hint {
  margin: 10px 0 0;
  color: var(--el-text-color-placeholder);
  font-size: 12px;
  line-height: 1.6;
}

@media (max-width: 768px) {
  .manage-head {
    display: none;
  }

  .manage-row {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    min-width: 0;
    padding: 14px;
  }

  .manage-row .list-cell-strong {
    font-size: 15px;
    line-height: 1.45;
  }

  .manage-row .list-cell-sub {
    margin-top: 0;
    font-size: 12.5px;
    line-height: 1.55;
  }

  .manage-row .manage-action {
    justify-content: flex-start;
    margin-top: 2px;
    padding-top: 10px;
    border-top: 1px solid var(--border-muted);
  }

  .manage-row .manage-action .el-button {
    min-height: 34px;
    padding: 6px 14px;
  }

  .notify-input {
    flex: 1 1 100%;
    min-width: 0;
  }

  .memory-row {
    align-items: flex-start;
    gap: 10px;
  }

  .memory-row .el-button {
    flex: none;
  }

  .memory-panel {
    padding: 14px;
    border-radius: 12px;
  }

  .memory-head {
    flex-wrap: wrap;
    gap: 10px;
  }

  .memory-row {
    gap: 10px;
  }

  .correction-row {
    flex-direction: column;
    align-items: stretch;
  }

  .correction-actions {
    justify-content: flex-start;
    padding-top: 2px;
  }

  .correction-correct {
    flex-basis: 100%;
  }
}
</style>

<style scoped>
.im-bot-section {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px dashed var(--border, #e2e6ee);
}
.im-bot-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 10px;
}
.im-bot-head h3 {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 20px;
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  color: var(--text, #1f2328);
}
.im-unsaved-tag {
  flex: none;
  font-weight: 500;
}
.im-bot-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 16px;
}
.im-field-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
}
.im-field-row .el-input {
  flex: 1;
  min-width: 0;
}
.im-field-row .el-button {
  flex: none;
  margin-left: 0;
}
.im-bot-section code {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-2, #f2f4f8);
  font-size: 11px;
}
@media (max-width: 900px) {
  .im-bot-grid {
    grid-template-columns: 1fr;
  }
}
</style>
