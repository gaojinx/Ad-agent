<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { Close, Document, Loading, Paperclip, Picture, Top } from '@element-plus/icons-vue'

import { ElMessage } from 'element-plus'

import type { AttachmentKind, AttachmentMeta } from '@/api/types'
import { useHealthStore } from '@/stores/health'

const props = defineProps<{
  loading: boolean
  /** 外部填充输入框（欢迎页示例 / 编辑重发）；ts 变化触发重新填充 */
  prefill?: { text: string; ts: number } | null
}>()
const emit = defineEmits<{ (event: 'submit', question: string, attachments: AttachmentMeta[]): void }>()

const MAX_FILES = 5
const MAX_SIZE = 10 * 1024 * 1024
const DOC_EXTENSIONS = ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'csv', 'txt', 'md', 'json']
const ACCEPT = 'image/*,.pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.md,.json'

const text = ref('')
const attachments = ref<AttachmentMeta[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const inputRef = ref<{ focus: () => void } | null>(null)
const dragging = ref(false)
const healthStore = useHealthStore()

function focusInput(): void {
  void nextTick(() => inputRef.value?.focus())
}

onMounted(focusInput)

watch(
  () => props.prefill,
  (value) => {
    if (!value?.text) return
    text.value = value.text
    focusInput()
  },
)

defineExpose({ focus: focusInput })

// 处理中仍可发送：新问题会进入队列等待依次执行；附件或文字任一存在即可发送
const canSubmit = computed(() => text.value.trim().length > 0 || attachments.value.length > 0)

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function extOf(name: string): string {
  const index = name.lastIndexOf('.')
  return index >= 0 ? name.slice(index + 1).toLowerCase() : ''
}

function kindOf(file: File): AttachmentKind | null {
  if (file.type.startsWith('image/')) return 'image'
  if (DOC_EXTENSIONS.includes(extOf(file.name))) return 'document'
  return null
}

function formatSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function addFiles(files: Iterable<File>): void {
  for (const file of files) {
    if (attachments.value.length >= MAX_FILES) {
      ElMessage.warning(`单条消息最多 ${MAX_FILES} 个附件`)
      break
    }
    const kind = kindOf(file)
    if (!kind) {
      ElMessage.warning(`不支持的文件类型：${file.name}`)
      continue
    }
    // 视觉模型未配置时图片必然解析失败，发送前就拦下并给出去处
    if (kind === 'image' && healthStore.loaded && !healthStore.visionReady) {
      ElMessage.warning(
        `未配置视觉模型，暂不能解析图片（${file.name}）；可在「设置 → AI 模型」配置后重试`,
      )
      continue
    }
    if (file.size > MAX_SIZE) {
      ElMessage.warning(`文件超过 10MB 上限：${file.name}`)
      continue
    }
    attachments.value.push({
      id: newId(),
      name: file.name,
      size: file.size,
      mime: file.type || `application/${extOf(file.name)}`,
      kind,
      preview_url: kind === 'image' ? URL.createObjectURL(file) : undefined,
      file,
    })
  }
}

function removeAttachment(id: string): void {
  const target = attachments.value.find((item) => item.id === id)
  if (target?.preview_url) URL.revokeObjectURL(target.preview_url)
  attachments.value = attachments.value.filter((item) => item.id !== id)
}

function pickFiles(): void {
  fileInput.value?.click()
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  if (input.files?.length) addFiles(input.files)
  input.value = ''
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  if (event.dataTransfer?.files?.length) addFiles(event.dataTransfer.files)
}

function onPaste(event: ClipboardEvent): void {
  const files = Array.from(event.clipboardData?.files ?? [])
  if (files.length) {
    event.preventDefault()
    addFiles(files)
  }
}

function submit(): void {
  if (!canSubmit.value) return
  // preview_url 所有权随消息移交（气泡内继续展示图片缩略图），发送前取消的附件才回收
  emit('submit', text.value.trim(), [...attachments.value])
  attachments.value = []
  text.value = ''
  focusInput()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' || event.isComposing) return
  // 带修饰键时保留换行（Ctrl / Cmd / Shift / Alt + Enter），单独 Enter 发送
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  submit()
}
</script>

<template>
  <div
    class="composer"
    :class="{ dragging }"
    @dragover.prevent="dragging = true"
    @dragleave.prevent="dragging = false"
    @drop.prevent="onDrop"
  >
    <div v-if="attachments.length" class="attach-list">
      <div v-for="item in attachments" :key="item.id" class="attach-chip">
        <img v-if="item.preview_url" :src="item.preview_url" class="attach-thumb" alt="" />
        <el-icon v-else :size="15" class="attach-icon">
          <Picture v-if="item.kind === 'image'" />
          <Document v-else />
        </el-icon>
        <span class="attach-name" :title="item.name">{{ item.name }}</span>
        <span class="attach-size">{{ formatSize(item.size) }}</span>
        <el-icon class="attach-remove" title="移除" @click="removeAttachment(item.id)">
          <Close />
        </el-icon>
      </div>
    </div>

    <el-input
      ref="inputRef"
      v-model="text"
      type="textarea"
      :autosize="{ minRows: 3, maxRows: 10 }"
      maxlength="500"
      resize="none"
      placeholder="用一句话问投放数据，也可以粘贴或拖入图片 / 文档"
      @keydown="onKeydown"
      @paste="onPaste"
    />

    <div class="composer-toolbar">
      <el-tooltip
        content="支持图片 / PDF / Word / Excel / CSV / TXT / MD / JSON，单个 10MB 内"
        placement="top"
        :show-after="150"
        :hide-after="0"
      >
        <el-button text class="attach-btn" aria-label="添加图片或文档" @click="pickFiles">
          <el-icon :size="16"><Paperclip /></el-icon>
        </el-button>
      </el-tooltip>
      <span class="composer-hint">Enter 发送 · Ctrl + Enter 换行</span>
      <el-tooltip content="发送" placement="top" :show-after="150" :hide-after="0">
        <button
          class="send-btn"
          :class="{ busy: loading }"
          :disabled="!canSubmit"
          aria-label="发送"
          @click="submit"
        >
          <el-icon v-if="loading" :size="17" class="is-loading"><Loading /></el-icon>
          <el-icon v-else :size="18"><Top /></el-icon>
        </button>
      </el-tooltip>
    </div>

    <input
      ref="fileInput"
      type="file"
      multiple
      hidden
      :accept="ACCEPT"
      @change="onFileChange"
    />
  </div>
</template>
