import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'

import { getExamples, postChat } from '@/api'
import type { AttachmentMeta, ChatHistoryItem, ChatRequest, ChatResponse, ExampleItem } from '@/api/types'
import { FALLBACK_EXAMPLES } from '@/constants/examples'

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  question?: string
  status: 'queued' | 'pending' | 'success' | 'error'
  response?: ChatResponse
  error?: string
  attachments?: AttachmentMeta[]
}

export interface NoticeItem {
  id: string
  ts: number
  type: 'anomaly' | 'error'
  title: string
  detail: string
  read: boolean
}

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

const HISTORY_STORAGE_KEY = 'ad-agent:chat-history'
const SESSION_STORAGE_KEY = 'ad-agent:session-id'
const MAX_PERSISTED = 20

function loadSessionId(): string {
  try {
    const raw = window.localStorage.getItem(SESSION_STORAGE_KEY)
    if (raw) return raw
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return newId()
}

function loadPersistedMessages(): ChatMessage[] {
  try {
    const raw = window.localStorage.getItem(HISTORY_STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(
        (item): item is ChatMessage =>
          !!item &&
          typeof item === 'object' &&
          typeof (item as ChatMessage).id === 'string' &&
          ((item as ChatMessage).role === 'user' || (item as ChatMessage).role === 'assistant') &&
          typeof (item as ChatMessage).text === 'string' &&
          // queued / pending 状态不恢复，避免刷新后出现无法推进的气泡
          ((item as ChatMessage).status === 'success' || (item as ChatMessage).status === 'error'),
      )
      .slice(-MAX_PERSISTED)
  } catch {
    return []
  }
}

function serializeMessage(message: ChatMessage): ChatMessage {
  // 附件只保留元数据，preview_url 是 blob URL，刷新后失效也不应落盘
  if (!message.attachments?.length) return message
  return {
    ...message,
    attachments: message.attachments.map(({ id, name, size, mime, kind }) => ({ id, name, size, mime, kind })),
  }
}

function persistMessages(list: ChatMessage[]): void {
  try {
    // queued / pending 状态不落盘，避免刷新后出现永远转圈或卡死的气泡
    const items = list
      .filter((message) => message.status === 'success' || message.status === 'error')
      .slice(-MAX_PERSISTED)
      .map(serializeMessage)
    window.localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(items))
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

export const useChatStore = defineStore('chat', () => {
  const messages = ref<ChatMessage[]>(loadPersistedMessages())
  const examples = ref<ExampleItem[]>(FALLBACK_EXAMPLES)
  const sessionId = ref<string>(loadSessionId())

  watch(
    messages,
    (list) => {
      persistMessages(list)
    },
    { deep: true },
  )

  watch(sessionId, (value) => {
    try {
      window.localStorage.setItem(SESSION_STORAGE_KEY, value)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  })

  /** 开启新对话：清空消息与高亮，并轮换后端会话标识。 */
  function newConversation(): void {
    messages.value = []
    highlight.value = null
    sessionId.value = newId()
    try {
      window.localStorage.removeItem(HISTORY_STORAGE_KEY)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  }

  const loading = computed(() => messages.value.some((message) => message.status === 'pending'))
  const hasMessages = computed(() => messages.value.length > 0)
  const queueCount = computed(() => messages.value.filter((message) => message.status === 'queued').length)

  /** 右侧面板定位消息用：id + 时间戳保证重复点击同一结果也能再次触发滚动 */
  const highlight = ref<{ id: string; ts: number } | null>(null)

  function highlightMessage(id: string): void {
    highlight.value = { id, ts: Date.now() }
  }

  const notices = ref<NoticeItem[]>([])
  const unreadNotices = computed(() => notices.value.filter((item) => !item.read).length)

  function pushNotice(type: NoticeItem['type'], title: string, detail: string): void {
    notices.value = [{ id: newId(), ts: Date.now(), type, title, detail, read: false }, ...notices.value].slice(0, 20)
  }

  function markNoticesRead(): void {
    for (const item of notices.value) item.read = true
  }

  function buildHistory(): ChatHistoryItem[] {
    const history: ChatHistoryItem[] = []
    for (const message of messages.value) {
      if (message.role === 'user' && message.status === 'success') {
        history.push({ role: 'user', content: message.text })
      } else if (message.role === 'assistant' && message.status === 'success' && message.response?.report) {
        history.push({ role: 'assistant', content: message.response.report })
      }
    }
    return history.slice(-6)
  }

  async function run(id: string, payload: ChatRequest): Promise<void> {
    const target = messages.value.find((message) => message.id === id)
    if (!target) return
    try {
      target.response = await postChat(payload)
      target.status = 'success'
      const anomalies = target.response.anomalies ?? []
      if (anomalies.length) {
        pushNotice(
          'anomaly',
          `发现 ${anomalies.length} 条指标异常`,
          anomalies
            .map((a) => `${a.object}：${a.metric_label ?? a.metric} ${a.value}`)
            .join('；')
            .slice(0, 80),
        )
      }
    } catch (error) {
      target.status = 'error'
      target.error = error instanceof Error ? error.message : '请求失败，请稍后重试'
      pushNotice('error', '请求执行失败', target.error.slice(0, 80))
    } finally {
      processQueue()
    }
  }

  async function startAsk(text: string, attachments?: AttachmentMeta[]): Promise<void> {
    const history = buildHistory()
    messages.value.push({ id: newId(), role: 'user', text, status: 'success', attachments })
    const assistantId = newId()
    messages.value.push({
      id: assistantId,
      role: 'assistant',
      text: '',
      question: text,
      status: 'pending',
      attachments,
    })
    await run(assistantId, { question: text, history, attachments, session_id: sessionId.value })
  }

  /** 当前请求结束后按顺序出队下一个排队问题。 */
  function processQueue(): void {
    const index = messages.value.findIndex(
      (message) => message.role === 'user' && message.status === 'queued',
    )
    if (index < 0) return
    const [queued] = messages.value.splice(index, 1)
    void startAsk(queued.text, queued.attachments)
  }

  async function ask(question: string, attachments?: AttachmentMeta[]): Promise<void> {
    const text = question.trim()
    if (!text && !attachments?.length) return
    if (loading.value) {
      // 处理中收到的新问题进入队列，等待依次发送
      messages.value.push({ id: newId(), role: 'user', text, status: 'queued', attachments })
      return
    }
    await startAsk(text, attachments)
  }

  function cancelQueued(id: string): void {
    const index = messages.value.findIndex((message) => message.id === id)
    if (index < 0) return
    if (messages.value[index].status === 'queued') messages.value.splice(index, 1)
  }

  async function resend(id: string): Promise<void> {
    const index = messages.value.findIndex((message) => message.id === id)
    if (index < 0) return
    const target = messages.value[index]
    if (target.role !== 'assistant' || (!target.question && !target.attachments?.length)) return
    const question = target.question ?? ''
    const attachments = target.attachments
    messages.value.splice(index, 1)
    const assistantId = newId()
    messages.value.push({
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      attachments,
    })
    await run(assistantId, { question, attachments, session_id: sessionId.value })
  }

  async function loadExamples(): Promise<void> {
    try {
      const result = await getExamples()
      if (result.items.length) examples.value = result.items
    } catch {
      examples.value = FALLBACK_EXAMPLES
    }
  }

  return {
    messages,
    examples,
    sessionId,
    loading,
    hasMessages,
    queueCount,
    highlight,
    highlightMessage,
    notices,
    unreadNotices,
    markNoticesRead,
    newConversation,
    ask,
    resend,
    cancelQueued,
    loadExamples,
  }
})
