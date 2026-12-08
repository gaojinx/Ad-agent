<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  AlarmClock,
  CopyDocument,
  Delete,
  Document,
  EditPen,
  Picture,
  Promotion,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import AnswerCard from '@/components/chat/AnswerCard.vue'
import QuestionComposer from '@/components/chat/QuestionComposer.vue'
import { WELCOME_GROUPS } from '@/constants/examples'
import type { ChatMessage, QueuedItem } from '@/stores/chat'
import { useChatStore } from '@/stores/chat'

const store = useChatStore()
const router = useRouter()

/* 外部填充输入框：欢迎页文件示例 / 编辑重发 */
const prefill = ref<{ text: string; ts: number } | null>(null)
const composerRef = ref<{ focus: () => void } | null>(null)

function fillComposer(question: string): void {
  prefill.value = { text: question, ts: Date.now() }
}

/** 欢迎页示例点击：prefill 项只填入输入框，其余直接发送 */
function runWelcomeExample(question: string, prefillOnly?: boolean): void {
  if (prefillOnly) fillComposer(question)
  else void store.ask(question)
}

/* 排队问题：点击文字或编辑按钮进入行内编辑，Enter 保存、Esc 取消 */
const editingId = ref<string | null>(null)
const editingText = ref('')

function startEdit(item: QueuedItem): void {
  editingId.value = item.id
  editingText.value = item.text
}

function saveEdit(): void {
  if (editingId.value) store.updateQueued(editingId.value, editingText.value)
  editingId.value = null
}

function cancelEdit(): void {
  editingId.value = null
}

/* 用户消息悬浮操作 */
async function copyQuestion(message: ChatMessage): Promise<void> {
  if (!message.text) return
  try {
    await navigator.clipboard.writeText(message.text)
    ElMessage.success('问题已复制')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

/** 编辑重发：移除该组问答，问题回到输入框供修改后重新发送 */
function editQuestion(message: ChatMessage): void {
  const text = message.text
  if (!store.removePair(message.id)) return
  fillComposer(text)
}

function removeQuestion(message: ChatMessage): void {
  if (store.removePair(message.id)) ElMessage.success('已删除该组问答')
}

/** 把这个问题变成定时任务：草稿写入 localStorage，任务页打开编辑器 */
function scheduleFromQuestion(message: ChatMessage): void {
  const name = message.text.trim().slice(0, 30) || '定时分析任务'
  try {
    window.localStorage.setItem('ad-agent:task-draft', JSON.stringify({ name, question: message.text }))
  } catch {
    /* localStorage 不可用时忽略，仅跳转 */
  }
  void router.push('/tasks')
}

// 切换对话后聚焦输入框
watch(
  () => store.activeConversationId,
  () => composerRef.value?.focus(),
)

const scroller = ref<HTMLElement | null>(null)
const atBottom = ref(true)

function onScroll(): void {
  const element = scroller.value
  if (!element) return
  atBottom.value = element.scrollHeight - element.scrollTop - element.clientHeight < 80
}

function scrollToBottom(): void {
  const element = scroller.value
  if (element) element.scrollTop = element.scrollHeight
}

/** 「回到最新」点击时平滑滚动到底部 */
function scrollToLatest(): void {
  const element = scroller.value
  if (element) element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' })
}

watch(
  () => store.messages.length,
  () => {
    atBottom.value = true
    void nextTick(scrollToBottom)
  },
)

watch(
  () => store.messages.map((message) => message.status).join('|'),
  () => {
    if (atBottom.value) void nextTick(scrollToBottom)
  },
)

// 切换对话后回到最新消息
watch(
  () => store.activeConversationId,
  () => {
    atBottom.value = true
    void nextTick(scrollToBottom)
  },
)

onMounted(() => {
  void store.loadExamples()
})

// 右侧面板搜索结果点击后，滚动到对应消息并闪烁提示
watch(
  () => (store.highlight ? `${store.highlight.id}:${store.highlight.ts}` : ''),
  async (key) => {
    if (!key) return
    await nextTick()
    const id = key.slice(0, key.lastIndexOf(':'))
    const element = scroller.value?.querySelector<HTMLElement>(`[data-mid="${id}"]`)
    if (!element) return
    element.scrollIntoView({ behavior: 'smooth', block: 'center' })
    element.classList.remove('msg-flash')
    void element.offsetWidth // 重置动画
    element.classList.add('msg-flash')
    window.setTimeout(() => element.classList.remove('msg-flash'), 1700)
  },
)
</script>

<template>
  <div class="chat-view">
    <div ref="scroller" class="chat-scroll" @scroll="onScroll">
      <div class="chat-inner">
        <section v-if="!store.hasMessages" class="welcome">
          <div class="welcome-card">
            <div class="welcome-badge">NL2SQL · 安全执行</div>
            <h1>问一句话，拿到投放日报</h1>
            <p>
              把「昨天哪个计划线索成本超标了」这类问题交给 Agent：自动生成受控 SQL、只读执行、识别异常并输出结论。
            </p>
            <div class="welcome-groups">
              <div v-for="group in WELCOME_GROUPS" :key="group.title" class="welcome-group">
                <p class="welcome-group-title">{{ group.title }}</p>
                <div class="tag-row">
                  <el-tag
                    v-for="item in group.items"
                    :key="item.question"
                    class="example-tag"
                    :class="{ prefill: item.prefill }"
                    effect="plain"
                    round
                    @click="runWelcomeExample(item.question, item.prefill)"
                  >
                    {{ item.label }}
                  </el-tag>
                </div>
              </div>
            </div>
            <div class="capability">
              <span>安全 SQL</span>
              <span>结果校验</span>
              <span>异常识别</span>
              <span>链路追踪</span>
            </div>
          </div>
        </section>

        <div
          v-for="message in store.messages"
          :key="message.id"
          class="message-row"
          :class="message.role"
          :data-mid="message.id"
        >
          <div v-if="message.role === 'user'" class="user-bubble-wrap">
            <div class="user-bubble">
              <span v-if="message.text" class="bubble-text">{{ message.text }}</span>
              <div v-if="message.attachments?.length" class="bubble-attach">
                <span
                  v-for="item in message.attachments"
                  :key="item.id"
                  class="bubble-file"
                  :title="item.name"
                >
                  <img v-if="item.preview_url" :src="item.preview_url" class="bubble-thumb" alt="" />
                  <el-icon v-else :size="14">
                    <Picture v-if="item.kind === 'image'" />
                    <Document v-else />
                  </el-icon>
                  <span class="bubble-file-name">{{ item.name }}</span>
                </span>
              </div>
            </div>
            <div class="bubble-actions">
              <el-tooltip content="复制问题" placement="top" :show-after="200" :hide-after="0">
                <button type="button" aria-label="复制问题" @click="copyQuestion(message)">
                  <el-icon :size="13"><CopyDocument /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="编辑后重发" placement="top" :show-after="200" :hide-after="0">
                <button type="button" aria-label="编辑后重发" @click="editQuestion(message)">
                  <el-icon :size="13"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="设为定时任务" placement="top" :show-after="200" :hide-after="0">
                <button type="button" aria-label="设为定时任务" @click="scheduleFromQuestion(message)">
                  <el-icon :size="13"><AlarmClock /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除这组问答" placement="top" :show-after="200" :hide-after="0">
                <button type="button" class="danger" aria-label="删除这组问答" @click="removeQuestion(message)">
                  <el-icon :size="13"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </div>
          <template v-else>
            <div class="ai-avatar" aria-hidden="true">
              <svg viewBox="0 0 32 32" width="32" height="32" role="img">
                <rect width="32" height="32" rx="8" fill="#21262d" stroke="#30363d" />
                <rect x="7" y="17" width="4" height="8" rx="1.5" fill="#e6edf3" />
                <rect x="14" y="12" width="4" height="13" rx="1.5" fill="#e6edf3" />
                <rect x="21" y="7" width="4" height="18" rx="1.5" fill="#4493f8" />
              </svg>
            </div>
            <AnswerCard
              :message="message"
              @retry="store.resend(message.id)"
              @ask="store.ask"
              @stop="store.stop(message.id)"
            />
          </template>
        </div>
      </div>
    </div>

    <Transition name="fade-up">
      <el-button v-if="!atBottom" class="back-latest" round @click="scrollToLatest">回到最新</el-button>
    </Transition>

    <div class="composer-wrap">
      <!-- 排队中的问题：停留在输入框上方，可编辑 / 直接发送 / 删除 -->
      <TransitionGroup name="queue" tag="div" class="queue-list">
        <div v-for="item in store.queue" :key="item.id" class="queue-card">
          <template v-if="editingId === item.id">
            <el-input
              v-model="editingText"
              type="textarea"
              :autosize="{ minRows: 1, maxRows: 4 }"
              maxlength="500"
              class="queue-edit-input"
              @keydown.enter.exact.prevent="saveEdit"
              @keydown.esc.prevent="cancelEdit"
            />
            <div class="queue-edit-hint">Enter 保存 · Esc 取消</div>
          </template>
          <template v-else>
            <span class="queue-tag">排队中</span>
            <span class="queue-text" title="点击编辑" @click="startEdit(item)">{{ item.text }}</span>
            <div class="queue-actions">
              <el-tooltip content="编辑" placement="top" :show-after="150" :hide-after="0">
                <button class="queue-btn" aria-label="编辑" @click="startEdit(item)">
                  <el-icon :size="14"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="直接发送" placement="top" :show-after="150" :hide-after="0">
                <button class="queue-btn primary" aria-label="直接发送" @click="store.sendQueuedNow(item.id)">
                  <el-icon :size="14"><Promotion /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除" placement="top" :show-after="150" :hide-after="0">
                <button class="queue-btn danger" aria-label="删除" @click="store.removeQueued(item.id)">
                  <el-icon :size="14"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </template>
        </div>
      </TransitionGroup>

      <QuestionComposer
        ref="composerRef"
        :loading="store.loading"
        :prefill="prefill"
        @submit="store.ask"
      />
      <p class="composer-tip">
        <template v-if="store.queueCount > 0">
          <span class="queue-tip">已排队 {{ store.queueCount }} 条，将依次自动发送 · </span>
        </template>
        Enter 发送 · Ctrl + Enter 换行
      </p>
    </div>
  </div>
</template>
