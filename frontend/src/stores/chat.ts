import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'
import { ElMessageBox } from 'element-plus'

import router from '@/router'
import { getExamples, parseFile, postChatStream } from '@/api'
import type {
  AttachmentMeta,
  ChatRequest,
  ChatResponse,
  ExampleItem,
  StreamNodeEvent,
} from '@/api/types'
import { ApiError, setApiToken } from '@/api/http'
import { FALLBACK_EXAMPLES } from '@/constants/examples'
import { downloadText } from '@/utils/csv'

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
  /** 本条回答的用户反馈，随会话持久化 */
  feedback?: 'up' | 'down'
  feedbackReason?: string
}

/** 一个对话会话：侧栏只展示一条入口，内部保存完整消息。 */
export interface Conversation {
  id: string
  title: string
  messages: ChatMessage[]
  createdAt: number
  updatedAt: number
  /** 置顶：会话列表排序时排在最前 */
  pinned?: boolean
}

/** 回收站中的对话：额外记录删除时间，用于计算保留期。 */
export interface TrashedConversation extends Conversation {
  deletedAt: number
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
  type: 'anomaly' | 'error' | 'skill'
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

const CONVERSATIONS_KEY = 'ad-agent:conversations'
const TRASH_KEY = 'ad-agent:trash-conversations'
const ACTIVE_CONVERSATION_KEY = 'ad-agent:active-conversation'
const NOTICES_KEY = 'ad-agent:notices'
// 旧版单会话存储：首次启动时迁移为一个对话，迁移后删除
const LEGACY_HISTORY_KEY = 'ad-agent:chat-history'
const LEGACY_SESSION_KEY = 'ad-agent:session-id'
const MAX_CONVERSATIONS = 50
const MAX_PERSISTED = 20
const MAX_TRASH = 100

/** 通知持久化：刷新后仍能看到最近的异常/失败/技能学习提醒 */
function loadNotices(): NoticeItem[] {
  try {
    const raw = window.localStorage.getItem(NOTICES_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(
        (item): item is NoticeItem =>
          !!item &&
          typeof item === 'object' &&
          typeof (item as NoticeItem).id === 'string' &&
          typeof (item as NoticeItem).title === 'string',
      )
      .slice(0, 20)
  } catch {
    return []
  }
}
/** 回收站保留天数：到期后自动清理 */
export const TRASH_RETENTION_DAYS = 30
const TRASH_RETENTION_MS = TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000

function clip(text: string, max = 28): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  return clean.length > max ? `${clean.slice(0, max)}…` : clean
}

function normalizeMessages(input: unknown): ChatMessage[] {
  if (!Array.isArray(input)) return []
  return input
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
}

function titleFromMessages(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === 'user' && message.text.trim())
  return first ? clip(first.text) : '新对话'
}

function createConversation(): Conversation {
  const ts = Date.now()
  return { id: newId(), title: '新对话', messages: [], createdAt: ts, updatedAt: ts }
}

function normalizeConversation(input: unknown): Conversation | null {
  if (!input || typeof input !== 'object') return null
  const item = input as Conversation
  if (typeof item.id !== 'string' || !Array.isArray(item.messages)) return null
  const messages = normalizeMessages(item.messages)
  const createdAt = Number(item.createdAt) || Date.now()
  return {
    id: item.id,
    title: item.title?.trim() || titleFromMessages(messages),
    messages,
    createdAt,
    updatedAt: Number(item.updatedAt) || createdAt,
    pinned: Boolean(item.pinned),
  }
}

function loadConversations(): Conversation[] {
  try {
    const raw = window.localStorage.getItem(CONVERSATIONS_KEY)
    if (raw) {
      const parsed: unknown = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        const list = parsed
          .map((item) => normalizeConversation(item))
          .filter((item): item is Conversation => item !== null)
          .slice(0, MAX_CONVERSATIONS)
        if (list.length) return list
      }
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }

  // 旧版单会话迁移：沿用原 session_id，保证后端多轮上下文不断
  try {
    const legacyMessages = normalizeMessages(
      JSON.parse(window.localStorage.getItem(LEGACY_HISTORY_KEY) ?? '[]'),
    )
    if (legacyMessages.length) {
      const id = window.localStorage.getItem(LEGACY_SESSION_KEY) || newId()
      const createdAt = legacyMessages[0].ts ?? Date.now()
      const updatedAt = legacyMessages[legacyMessages.length - 1].ts ?? createdAt
      window.localStorage.removeItem(LEGACY_HISTORY_KEY)
      window.localStorage.removeItem(LEGACY_SESSION_KEY)
      return [
        { id, title: titleFromMessages(legacyMessages), messages: legacyMessages, createdAt, updatedAt },
      ]
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return []
}

function loadActiveId(list: Conversation[]): string {
  try {
    const stored = window.localStorage.getItem(ACTIVE_CONVERSATION_KEY)
    if (stored && list.some((item) => item.id === stored)) return stored
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return list[0]?.id ?? ''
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

function persistTrash(list: TrashedConversation[]): void {
  try {
    const payload = list.map((item) => ({
      ...item,
      messages: item.messages.slice(-MAX_PERSISTED).map(serializeMessage),
    }))
    window.localStorage.setItem(TRASH_KEY, JSON.stringify(payload))
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/** 读取回收站：自动丢弃超过保留期的记录，避免启动后还存在过期数据。 */
function loadTrash(): TrashedConversation[] {
  try {
    const raw = window.localStorage.getItem(TRASH_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const now = Date.now()
    const list = parsed
      .map((item) => {
        const conversation = normalizeConversation(item)
        if (!conversation) return null
        const deletedAt = Number((item as { deletedAt?: unknown }).deletedAt) || now
        return { ...conversation, deletedAt }
      })
      .filter(
        (item): item is TrashedConversation =>
          item !== null && now - item.deletedAt < TRASH_RETENTION_MS,
      )
      .sort((a, b) => b.deletedAt - a.deletedAt)
      .slice(0, MAX_TRASH)
    if (list.length !== parsed.length) persistTrash(list)
    return list
  } catch {
    return []
  }
}

export const useChatStore = defineStore('chat', () => {
  const conversations = ref<Conversation[]>(loadConversations())
  if (!conversations.value.length) conversations.value = [createConversation()]
  const trash = ref<TrashedConversation[]>(loadTrash())
  const activeId = ref<string>(loadActiveId(conversations.value))
  if (!conversations.value.some((item) => item.id === activeId.value)) {
    activeId.value = conversations.value[0].id
  }

  const activeConversation = computed(
    () => conversations.value.find((item) => item.id === activeId.value) ?? conversations.value[0],
  )
  const messages = computed<ChatMessage[]>(() => activeConversation.value?.messages ?? [])
  const sessionId = computed(() => activeConversation.value?.id ?? '')
  const activeConversationId = computed(() => activeConversation.value?.id ?? '')
  /** 置顶优先，其余按最近更新时间倒序，供侧栏展示 */
  const sortedConversations = computed(() =>
    [...conversations.value].sort(
      (a, b) => Number(b.pinned ?? false) - Number(a.pinned ?? false) || b.updatedAt - a.updatedAt,
    ),
  )

  watch(
    conversations,
    (list) => {
      try {
        const payload = list.map((item) => ({
          ...item,
          messages: item.messages
            .filter((message) => message.status === 'success' || message.status === 'error')
            .slice(-MAX_PERSISTED)
            .map(serializeMessage),
        }))
        window.localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify(payload))
      } catch {
        /* localStorage 不可用时忽略 */
      }
    },
    { deep: true },
  )

  watch(activeId, (value) => {
    try {
      window.localStorage.setItem(ACTIVE_CONVERSATION_KEY, value)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  })

  watch(trash, (list) => persistTrash(list), { deep: true })

  const trashCount = computed(() => trash.value.length)

  const examples = ref<ExampleItem[]>(FALLBACK_EXAMPLES)

  /** 开启新对话：保留旧对话，新建一条空白会话并切换过去；排队中的问题不丢弃。 */
  function newConversation(): void {
    const current = activeConversation.value
    if (current && !current.messages.length) {
      // 当前已是空白会话，不重复创建入口
      highlight.value = null
      return
    }
    const conv = createConversation()
    conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conv.id
    highlight.value = null
  }

  function openConversation(id: string): void {
    if (!conversations.value.some((item) => item.id === id)) return
    if (id === activeId.value) return
    activeId.value = id
    highlight.value = null
  }

  function conversationHasPending(id: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    return !!conv?.messages.some((message) => message.status === 'pending')
  }

  /** 删除指定对话：移入回收站保留 30 天；正在生成回答的对话不允许删除。 */
  function deleteConversations(ids: string[]): number {
    const targetIds = new Set(
      ids.filter((id) => {
        const conv = conversations.value.find((item) => item.id === id)
        return !!conv && !conv.messages.some((message) => message.status === 'pending')
      }),
    )
    if (!targetIds.size) return 0

    const deletedAt = Date.now()
    const removed = conversations.value
      .filter((item) => targetIds.has(item.id))
      .map((item) => ({ ...item, deletedAt }))
    trash.value = [...removed, ...trash.value].slice(0, MAX_TRASH)

    conversations.value = conversations.value.filter((item) => !targetIds.has(item.id))
    if (!conversations.value.length) conversations.value = [createConversation()]
    if (targetIds.has(activeId.value)) {
      activeId.value = [...conversations.value].sort((a, b) => b.updatedAt - a.updatedAt)[0].id
      highlight.value = null
    }
    return targetIds.size
  }

  function deleteConversation(id: string): boolean {
    return deleteConversations([id]) > 0
  }

  /** 从回收站恢复对话并切换到该对话。 */
  function restoreConversation(id: string): boolean {
    const item = trash.value.find((entry) => entry.id === id)
    if (!item) return false
    trash.value = trash.value.filter((entry) => entry.id !== id)
    const { deletedAt: _deletedAt, ...conversation } = item
    if (conversations.value.some((entry) => entry.id === conversation.id)) {
      conversation.id = newId()
    }
    conversations.value = [conversation, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conversation.id
    return true
  }

  /** 彻底删除回收站中的单个对话。 */
  function purgeConversation(id: string): boolean {
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.id !== id)
    return trash.value.length < before
  }

  /** 清空回收站，返回清理数量。 */
  function emptyTrash(): number {
    const count = trash.value.length
    trash.value = []
    return count
  }

  /** 清理超过保留期的记录，返回清理数量。 */
  function purgeExpiredTrash(): number {
    const deadline = Date.now() - TRASH_RETENTION_MS
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.deletedAt > deadline)
    return before - trash.value.length
  }

  const loading = computed(() =>
    conversations.value.some((item) => item.messages.some((message) => message.status === 'pending')),
  )
  const hasMessages = computed(() => messages.value.length > 0)
  const queue = ref<QueuedItem[]>([])
  const queueCount = computed(() => queue.value.length)

  /** 右侧面板定位消息用：id + 时间戳保证重复点击同一结果也能再次触发滚动 */
  const highlight = ref<{ id: string; ts: number } | null>(null)

  function highlightMessage(id: string): void {
    highlight.value = { id, ts: Date.now() }
  }

  const notices = ref<NoticeItem[]>(loadNotices())
  const unreadNotices = computed(() => notices.value.filter((item) => !item.read).length)

  watch(
    notices,
    (list) => {
      try {
        window.localStorage.setItem(NOTICES_KEY, JSON.stringify(list.slice(0, 20)))
      } catch {
        /* localStorage 不可用时忽略 */
      }
    },
    { deep: true },
  )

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

  function ownerOf(messageId: string): Conversation | undefined {
    return conversations.value.find((item) =>
      item.messages.some((message) => message.id === messageId),
    )
  }

  /** 进行中请求的中断句柄：停止生成用 */
  const controllers = new Map<string, AbortController>()

  function stop(messageId: string): void {
    controllers.get(messageId)?.abort()
  }

  function isAbortError(error: unknown): boolean {
    return error instanceof DOMException && error.name === 'AbortError'
  }

  /** 后端开启 API_TOKEN 后 401：弹窗收集令牌，写入 localStorage 供后续请求自动携带 */
  async function promptApiToken(): Promise<string | null> {
    try {
      const { value } = await ElMessageBox.prompt(
        '后端已开启访问鉴权（API_TOKEN），请输入访问令牌后重试。令牌会保存在本机浏览器。',
        '需要访问令牌',
        { confirmButtonText: '确认', cancelButtonText: '取消', inputType: 'password' },
      )
      return value?.trim() || null
    } catch {
      return null
    }
  }

  async function run(
    id: string,
    payload: ChatRequest,
    attachments?: AttachmentMeta[],
  ): Promise<void> {
    const target = ownerOf(id)?.messages.find((message) => message.id === id)
    if (!target) return
    const conversation = ownerOf(id)

    const controller = new AbortController()
    controllers.set(id, controller)
    // 附件只上传一次；401 重试时复用 file_id
    let attachmentIds: string[] | null = null

    const send = async (): Promise<void> => {
      if (attachmentIds === null) attachmentIds = await uploadAttachments(attachments)
      target.response = await postChatStream(
        { ...payload, attachment_ids: attachmentIds },
        {
          onNode: (event) => {
            target.progress = [...(target.progress ?? []), event]
          },
          signal: controller.signal,
        },
      )
    }

    const finishSuccess = (): void => {
      target.progress = undefined
      target.status = 'success'
      const anomalies = target.response?.anomalies ?? []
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
    }

    const fail = (message: string): void => {
      target.status = 'error'
      target.error = message
      pushNotice('error', '请求执行失败', message.slice(0, 80))
    }

    let authRetried = false
    try {
      try {
        await send()
        finishSuccess()
      } catch (error) {
        if (isAbortError(error)) {
          target.status = 'error'
          target.error = '已停止生成'
        } else if (error instanceof ApiError && error.status === 401 && !authRetried) {
          // 令牌缺失/失效：收集一次并重试
          authRetried = true
          const token = await promptApiToken()
          if (!token) {
            fail('需要 API 访问令牌：可在「设置 → 数据管理」填写后重试')
          } else {
            setApiToken(token)
            try {
              await send()
              finishSuccess()
            } catch (retryError) {
              fail(
                isAbortError(retryError)
                  ? '已停止生成'
                  : retryError instanceof Error
                    ? retryError.message
                    : '请求失败，请稍后重试',
              )
            }
          }
        } else {
          fail(error instanceof Error ? error.message : '请求失败，请稍后重试')
        }
      }
    } finally {
      controllers.delete(id)
      if (conversation) conversation.updatedAt = Date.now()
      processQueue()
    }
  }

  async function startAsk(text: string, attachments?: AttachmentMeta[]): Promise<void> {
    const ts = Date.now()
    const conv = activeConversation.value ?? conversations.value[0]
    if (!conv) return
    // 仅附件消息给一个默认问题，后端 ChatRequest.question 要求非空
    const question = text || (attachments?.length ? '请分析附件内容' : '')
    conv.messages.push({ id: newId(), role: 'user', text: question, status: 'success', attachments, ts })
    if (conv.title === '新对话') {
      conv.title = text.trim() ? clip(text) : attachments?.[0]?.name ? clip(attachments[0].name) : '新对话'
    }
    conv.updatedAt = ts
    const assistantId = newId()
    conv.messages.push({
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      attachments,
      ts,
    })
    await run(assistantId, { question, session_id: conv.id }, attachments)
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
    const conv = activeConversation.value
    if (!conv) return
    const index = conv.messages.findIndex((message) => message.id === id)
    if (index < 0) return
    const target = conv.messages[index]
    if (target.role !== 'assistant' || (!target.question && !target.attachments?.length)) return
    const question = target.question ?? ''
    const attachments = target.attachments
    conv.messages.splice(index, 1)
    const assistantId = newId()
    // 原位插入新的 pending 气泡：重试历史消息时回答不会跑到对话末尾
    conv.messages.splice(index, 0, {
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      attachments,
    })
    await run(assistantId, { question, session_id: conv.id }, attachments)
  }

  async function loadExamples(): Promise<void> {
    try {
      const result = await getExamples()
      if (result.items.length) examples.value = result.items
    } catch {
      examples.value = FALLBACK_EXAMPLES
    }
  }

  /** 从其他页面（看板/评估）发起提问：先切回问数页再发送 */
  async function navigateAsk(question: string): Promise<void> {
    const text = question.trim()
    if (!text) return
    if (router.currentRoute.value.path !== '/chat') await router.push('/chat')
    await ask(text)
  }

  function renameConversation(id: string, title: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    const clean = title.trim().replace(/\s+/g, ' ')
    if (!conv || !clean) return false
    conv.title = clean // 重命名不改 updatedAt，排序保持不变
    return true
  }

  function togglePinned(id: string): void {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return
    conv.pinned = !conv.pinned
  }

  /** 删除一组问答（用户消息 + 紧随的回答）；删除的是用户消息时连带回答。 */
  function removePair(messageId: string): boolean {
    for (const conv of conversations.value) {
      const index = conv.messages.findIndex((message) => message.id === messageId)
      if (index < 0) continue
      const count =
        conv.messages[index].role === 'user' && conv.messages[index + 1]?.role === 'assistant'
          ? 2
          : 1
      conv.messages.splice(index, count)
      conv.updatedAt = Date.now()
      return true
    }
    return false
  }

  /** 把整个对话导出为 Markdown 文件 */
  function exportConversation(id: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return false
    const lines: string[] = [`# ${conv.title}`, '']
    for (const message of conv.messages) {
      if (message.role === 'user') {
        lines.push('## 提问', '', message.text || '（仅附件）', '')
        const names = (message.attachments ?? []).map((item) => item.name).filter(Boolean)
        if (names.length) lines.push(`> 附件：${names.join('、')}`, '')
      } else if (message.status === 'success') {
        lines.push('### 回答', '', message.response?.report || '（无报告内容）', '')
      } else if (message.status === 'error') {
        lines.push('### 回答（失败）', '', message.error || '请求失败', '')
      }
    }
    const safeName = conv.title.replace(/[\\/:*?"<>|]/g, '_').slice(0, 40) || '对话'
    downloadText(`ad-agent-${safeName}`, lines.join('\n'))
    return true
  }

  /** 记录单条回答的反馈（点赞/点踩），随会话持久化 */
  function setMessageFeedback(
    messageId: string,
    feedback: 'up' | 'down' | null,
    reason?: string,
  ): void {
    for (const conv of conversations.value) {
      const message = conv.messages.find((item) => item.id === messageId)
      if (!message) continue
      if (feedback === null) {
        message.feedback = undefined
        message.feedbackReason = undefined
      } else {
        message.feedback = feedback
        message.feedbackReason = reason
      }
      return
    }
  }

  function clearNotices(): void {
    notices.value = []
  }

  return {
    messages,
    conversations,
    sortedConversations,
    activeConversationId,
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
    pushNotice,
    markNoticesRead,
    clearNotices,
    trash,
    trashCount,
    newConversation,
    openConversation,
    deleteConversation,
    deleteConversations,
    restoreConversation,
    purgeConversation,
    emptyTrash,
    purgeExpiredTrash,
    conversationHasPending,
    renameConversation,
    togglePinned,
    exportConversation,
    removePair,
    setMessageFeedback,
    navigateAsk,
    stop,
    ask,
    resend,
    sendQueuedNow,
    updateQueued,
    removeQueued,
    loadExamples,
  }
})
