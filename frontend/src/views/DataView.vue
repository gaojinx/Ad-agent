<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Delete, Download, Key, RefreshLeft, Remove } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { getSessionTurns, getSettings, testNotifyWebhook, updateSettings, usingMock } from '@/api'
import { clearMemories, deleteMemory, listMemories } from '@/api/chat'
import { getApiToken, setApiToken } from '@/api/http'
import type { MemoryItem, SessionTurn } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import type { ChatMessage } from '@/stores/chat'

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
  if (usingMock) return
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

onMounted(() => {
  void loadMemories()
  void loadNotifySettings()
})

/* 通知推送：站内通知写库后同步推一份到 webhook（企业微信/飞书/钉钉/通用） */
const notifyUrl = ref('')
const notifyMasked = ref('')
const notifyConfigured = ref(false)
const notifyPlatform = ref('')
const notifySaving = ref(false)
const notifyTesting = ref(false)

const PLATFORM_LABEL: Record<string, string> = {
  wecom: '企业微信',
  feishu: '飞书',
  dingtalk: '钉钉',
  generic: '通用 webhook',
}

const platformLabel = computed(() => PLATFORM_LABEL[notifyPlatform.value] ?? '通用 webhook')
const notifyDisabled = computed(() => usingMock)

function applyNotifySettings(payload: {
  masked?: string
  configured?: boolean
  platform?: string
}): void {
  notifyMasked.value = payload.masked ?? ''
  notifyConfigured.value = Boolean(payload.configured)
  notifyPlatform.value = payload.platform ?? ''
}

async function loadNotifySettings(): Promise<void> {
  if (usingMock) return
  try {
    const settings = await getSettings()
    applyNotifySettings({
      masked: settings.notify_webhook_masked,
      configured: settings.notify_webhook_configured,
      platform: settings.notify_webhook_platform,
    })
  } catch {
    // 设置接口不可用时不阻塞页面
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

const hasApiToken = computed(() => Boolean(getApiToken()))

/** 后端开启 API_TOKEN 鉴权时填写访问令牌；请求会自动携带 Authorization 头 */
async function editApiToken(): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt(
      '后端环境变量 API_TOKEN 非空时，问数等接口需要携带访问令牌。留空提交可清除已保存的令牌。',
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

function restoredId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

/** 服务端轮次 -> 本地消息对；assistant 侧拼最小可渲染的 response。 */
function turnsToMessages(turns: SessionTurn[]): ChatMessage[] {
  const messages: ChatMessage[] = []
  for (const turn of turns) {
    messages.push({
      id: restoredId(),
      role: 'user',
      text: turn.question,
      status: 'success',
    })
    messages.push({
      id: restoredId(),
      role: 'assistant',
      text: '',
      question: turn.question,
      status: 'success',
      response: {
        request_id: '',
        question: turn.question,
        intent: turn.intent === 'unsafe' || turn.intent === 'out_of_scope' ? turn.intent : 'in_scope',
        intent_reason: '',
        sql: turn.sql,
        sql_valid: Boolean(turn.sql),
        validate_msg: '',
        retry_count: 0,
        columns: [],
        column_meta: [],
        rows: [],
        row_count: 0,
        truncated: false,
        anomalies: [],
        report: turn.answer,
        trace: [],
        latency_ms: 0,
        model: '',
        created_at: turn.created_at,
      },
    })
  }
  return messages
}

async function restoreFromServer(): Promise<void> {
  if (!chatStore.sessionId) return
  if (usingMock) {
    ElMessage.info('模拟模式未连接后端，无法恢复服务端会话')
    return
  }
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
    chatStore.messages.splice(0, chatStore.messages.length, ...turnsToMessages(turns))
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
  if (!(await confirmAction('将清除浏览器本地保存的模型设置与访问令牌（不影响后端配置）。'))) return
  for (const key of localKeys) window.localStorage.removeItem(key)
  ElMessage.success('本地设置缓存已清除')
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>数据管理</h1>
          <p>管理本地会话数据与浏览器缓存，清空类操作不可恢复，请谨慎确认。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">浏览器本地数据</el-tag>
        </div>
      </header>

      <section class="memory-panel notify-panel">
        <div class="memory-head">
          <div>
            <h2>通知推送</h2>
            <p>
              站内通知（指标异常、执行失败、技能学习）写库后同步推一份到 webhook，人不在电脑前也能收到。
            </p>
          </div>
          <div class="memory-actions">
            <el-tag v-if="notifyConfigured" size="small" effect="plain" type="success">
              {{ platformLabel }} · 已配置
            </el-tag>
            <el-tag v-else size="small" effect="plain">未配置</el-tag>
          </div>
        </div>

        <div class="notify-form">
          <el-input
            v-model="notifyUrl"
            class="notify-input"
            :disabled="notifyDisabled"
            :placeholder="
              notifyConfigured
                ? `已保存：${notifyMasked}（留空不修改，重新填写可覆盖）`
                : 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...'
            "
            clearable
          />
          <el-button size="small" :disabled="notifyDisabled" :loading="notifySaving" @click="saveNotify">
            保存
          </el-button>
          <el-button size="small" :disabled="notifyDisabled" :loading="notifyTesting" @click="testNotify">
            测试推送
          </el-button>
          <el-button
            v-if="notifyConfigured"
            size="small"
            type="danger"
            plain
            :disabled="notifyDisabled"
            :loading="notifySaving"
            @click="clearNotify"
          >
            清除
          </el-button>
        </div>

        <p class="notify-hint">
          企业微信 / 飞书 / 钉钉群机器人可直接填 webhook，会自动按对应格式发送；其它平台（个人微信、QQ）
          没有官方机器人接口，建议用自建接收端或 n8n、Server 酱等中转，按通用 JSON 接收 event、text 字段。
          {{ notifyDisabled ? '当前为模拟模式，配置只在真实后端生效。' : '' }}
        </p>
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
              本地最多保留最近 20 条消息；服务端按会话完整存档，可拉取最近 50 轮补齐展示。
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
              当前 {{ messageCount }} 条消息；仅重置当前会话，历史对话保留在侧边栏与回收站。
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
              当前 {{ noticeCount }} 条通知，清空后顶部通知角标归零。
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
              {{ hasApiToken ? '已配置，问数请求会自动携带。' : '未配置；后端开启 API_TOKEN 鉴权时问数会返回 401，可在此填写。' }}
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button size="small" @click="editApiToken">
                {{ hasApiToken ? '更新' : '配置' }}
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
              移除浏览器保存的模型设置与访问令牌，主题偏好与对话记录保留。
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
            <p>只记录稳定偏好与画像，按相关度和时效召回；可按条删除或全部清空。</p>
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
            {{ usingMock ? '模拟模式不读取服务端记忆。' : '还没有长期记忆。聊天中明确说“记住……”后会自动沉淀。' }}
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
  gap: 8px;
  flex-shrink: 0;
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

/* 通知推送：正向配置区块，放在列表上方 */
.notify-panel {
  margin-top: 0;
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
</style>
