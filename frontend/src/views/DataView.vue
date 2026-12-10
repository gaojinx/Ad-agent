<script setup lang="ts">
import { computed, ref } from 'vue'

import { Delete, Download, Key, RefreshLeft, Remove } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { getSessionTurns, usingMock } from '@/api'
import { getApiToken, setApiToken } from '@/api/http'
import type { SessionTurn } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import type { ChatMessage } from '@/stores/chat'

const chatStore = useChatStore()

const messageCount = computed(() => chatStore.messages.length)
const noticeCount = computed(() => chatStore.notices.length)
const restoring = ref(false)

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
    </div>
  </div>
</template>
