<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'

import { Delete, Document, EditPen, Picture, Promotion } from '@element-plus/icons-vue'

import AnswerCard from '@/components/chat/AnswerCard.vue'
import QuestionComposer from '@/components/chat/QuestionComposer.vue'
import type { QueuedItem } from '@/stores/chat'
import { useChatStore } from '@/stores/chat'

const store = useChatStore()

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
            <div class="tag-row">
              <el-tag
                v-for="item in store.examples"
                :key="item.question"
                class="example-tag"
                effect="plain"
                round
                @click="store.ask(item.question)"
              >
                {{ item.label }}
              </el-tag>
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
          <div v-if="message.role === 'user'" class="user-bubble">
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

      <QuestionComposer :loading="store.loading" @submit="store.ask" />
      <p class="composer-tip">
        <template v-if="store.queueCount > 0">
          <span class="queue-tip">已排队 {{ store.queueCount }} 条，将依次自动发送 · </span>
        </template>
        Enter 发送 · Ctrl + Enter 换行
      </p>
    </div>
  </div>
</template>
