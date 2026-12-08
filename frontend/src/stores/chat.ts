import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'

import { getExamples, parseFile, postChatStream } from '@/api'
import type {
  AttachmentMeta,
  ChatRequest,
  ChatResponse,
  ExampleItem,
  StreamNodeEvent,
} from '@/api/types'
import { FALLBACK_EXAMPLES } from '@/constants/examples'

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  question?: string
  status: 'pending' | 'success' | 'error'
  response?: ChatResponse
  error?: string
  attachments?: AttachmentMeta[]
  ts?: number
  /** SSE 实时节点进度，仅 pending 期间存在，不落盘 */
  progress?: StreamNodeEvent[]
}

/** 排队中的问题草稿：停留在输入框上方，可编辑 / 直接发送 / 删除 */
export interface QueuedItem {
  id: string
  text: string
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
  const copy: ChatMessage = { ...message }
  delete copy.progress
  // 附件只保留元数据，preview_url 是 blob URL，刷新后失效也不应落盘
  if (!copy.attachments?.length) return copy
  return {
    ...copy,
    attachments: copy.attachments.map(({ id, name, size, mime, kind }) => ({ id, name, size, mime, kind })),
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
  const queue = ref<QueuedItem[]>([])
  const queueCount = computed(() => queue.value.length)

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

  /** 发送前把本地文件逐个换成后端 file_id；多轮上下文由后端 session_id 维护。 */
  async function uploadAttachments(attachments?: AttachmentMeta[]): Promise<string[]> {
    if (!attachments?.length) return []
    const missing = attachments.find((item) => !item.file)
    if (missing) {
      throw new Error(`附件「${missing.name}」已失效，请重新上传后再发送`)
    }
    const ids: string[] = []
    for (const item of attachments) {
      const parsed = await parseFile(item.file as File)
      if (!parsed.file_id) {
        throw new Error(`附件「${item.name}」上传失败，请重试`)
      }
      ids.push(parsed.file_id)
    }
    return ids
  }

  async function run(
    id: string,
    payload: ChatRequest,
    attachments?: AttachmentMeta[],
  ): Promise<void> {
    const target = messages.value.find((message) => message.id === id)
    if (!target) return
    try {
      const attachmentIds = await uploadAttachments(attachments)
      target.response = await postChatStream(
        { ...payload, attachment_ids: attachmentIds },
        {
          onNode: (event) => {
            target.progress = [...(target.progress ?? []), event]
          },
        },
      )
      target.progress = undefined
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
    const ts = Date.now()
    // 仅附件消息给一个默认问题，后端 ChatRequest.question 要求非空
    const question = text || (attachments?.length ? '请分析附件内容' : '')
    messages.value.push({ id: newId(), role: 'user', text: question, status: 'success', attachments, ts })
    const assistantId = newId()
    messages.value.push({
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      attachments,
      ts,
    })
    await run(assistantId, { question, session_id: sessionId.value }, attachments)
  }

  /** 当前请求结束后按顺序出队下一个排队问题。 */
  function processQueue(): void {
    const [next] = queue.value
    if (!next) return
    queue.value = queue.value.slice(1)
    void startAsk(next.text, next.attachments)
  }

  async function ask(question: string, attachments?: AttachmentMeta[]): Promise<void> {
    const text = question.trim()
    if (!text && !attachments?.length) return
    if (loading.value) {
      // 处理中收到的新问题进入输入框上方的队列，等待依次发送
      queue.value = [...queue.value, { id: newId(), text, attachments }]
      return
    }
    await startAsk(text, attachments)
  }

  /** 直接发送：空闲则立即执行；忙则插队到队首，当前请求结束后最先执行。 */
  function sendQueuedNow(id: string): void {
    const index = queue.value.findIndex((item) => item.id === id)
    if (index < 0) return
    const [item] = queue.value.splice(index, 1)
    if (!loading.value) {
      void startAsk(item.text, item.attachments)
    } else {
      queue.value = [item, ...queue.value]
    }
  }

  /** 编辑排队内容；清空文字且有附件时视为仅发送附件。 */
  function updateQueued(id: string, text: string): void {
    const target = queue.value.find((item) => item.id === id)
    if (!target) return
    const clean = text.trim()
    if (!clean && !target.attachments?.length) {
      removeQueued(id)
      return
    }
    target.text = clean
  }

  function removeQueued(id: string): void {
    queue.value = queue.value.filter((item) => item.id !== id)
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
    await run(assistantId, { question, session_id: sessionId.value }, attachments)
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
    queue,
    queueCount,
    highlight,
    highlightMessage,
    notices,
    unreadNotices,
    markNoticesRead,
    newConversation,
    ask,
    resend,
    sendQueuedNow,
    updateQueued,
    removeQueued,
    loadExamples,
  }
})
