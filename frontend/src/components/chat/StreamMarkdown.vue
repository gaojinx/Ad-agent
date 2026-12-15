<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/common'
import { marked } from 'marked'

import { translateMarkdownTables } from '@/constants/fieldLabels'

/**
 * 流式 Markdown 渲染：按“已完成块 + 末尾未完成块”分段渲染。
 *
 * 只有正在增长的最后一块重新解析，已完成的块按文本缓存住，所以逐 token
 * 到达时不会整段重排、也不会闪烁；未闭合的代码块用浅色占位提示。
 */
const props = withDefaults(
  defineProps<{
    markdown: string
    /** 仍在流式接收：末尾块标记为进行中 */
    streaming?: boolean
  }>(),
  { streaming: false },
)

const FENCE = /^\s*(`{3,}|~{3,})/

marked.setOptions({ gfm: true, breaks: true })

const renderer = new marked.Renderer()
renderer.code = ({ text, lang }: { text: string; lang?: string }) => {
  const language = (lang || '').trim().split(/\s+/)[0]
  let body: string
  let label = language
  if (language && hljs.getLanguage(language)) {
    body = hljs.highlight(text, { language, ignoreIllegals: true }).value
  } else if (text.trim()) {
    // 未标注语言：自动识别（只在常用语言里挑），识别不出按纯文本转义
    const auto = hljs.highlightAuto(text)
    body = auto.value
    label = language || auto.language || 'text'
  } else {
    body = ''
    label = language || 'text'
  }
  return (
    `<div class="code-block">` +
    `<div class="code-head"><span class="code-lang">${label}</span></div>` +
    `<pre><code class="hljs">${body}</code></pre>` +
    `</div>`
  )
}
marked.use({ renderer })

/** 数字区间用全角波浪线，避免被当成删除线 */
function prepare(markdown: string): string {
  return translateMarkdownTables(markdown).replace(/(\d)\s*~\s*(\d)/g, '$1～$2')
}

function renderHtml(markdown: string): string {
  if (!markdown.trim()) return ''
  return DOMPurify.sanitize(marked.parse(prepare(markdown), { async: false }) as string)
}

/** 把 Markdown 切成“以空行分隔的顶层块”，跳过代码块内部 */
interface MDBlock {
  text: string
  /** 代码围栏未闭合：内容还不完整 */
  openFence: boolean
  /** 末尾正在接收的块 */
  tail: boolean
}

const blocks = computed<MDBlock[]>(() => {
  const source = props.markdown ?? ''
  if (!source.trim()) return []
  const lines = source.split('\n')
  const done: MDBlock[] = []
  let buf: string[] = []
  let fence: string | null = null
  for (const line of lines) {
    const match = line.match(FENCE)
    if (match) {
      if (!fence) fence = match[1]
      else if (match[1][0] === fence[0] && match[1].length >= fence.length) fence = null
    }
    buf.push(line)
    if (!fence && !line.trim()) {
      const text = buf.join('\n')
      if (text.trim()) done.push({ text, openFence: false, tail: false })
      buf = []
    }
  }
  const rest = buf.join('\n')
  const result = [...done]
  if (rest.trim()) result.push({ text: rest, openFence: Boolean(fence), tail: true })
  return result
})

/** 已完成块的 HTML 缓存：同一段文本只解析一次 */
const cache = new Map<string, string>()

/**
 * 末尾块（正在增长的那一段）解析成本最高：marked + DOMPurify 每次都要整段重跑。
 * 流式时按 ~90ms 节拍重解析，中间的 token 直接沿用上一版 HTML，肉眼仍是连续输出，
 * 但解析次数从「每个 token 一次」降到「每秒 10 次左右」。
 */
const TAIL_PARSE_MS = 90
const tailTick = ref(0)
let tailTimer: number | undefined
let tailHtml = ''
let tailHtmlAt = -1

function startTailClock(): void {
  if (tailTimer !== undefined) return
  tailTimer = window.setInterval(() => {
    tailTick.value += 1
  }, TAIL_PARSE_MS)
}

function stopTailClock(): void {
  if (tailTimer === undefined) return
  window.clearInterval(tailTimer)
  tailTimer = undefined
}

watch(
  () => props.streaming,
  (streaming) => {
    if (streaming) {
      startTailClock()
      return
    }
    // 收流：停表并把末尾块强制重解析一次，保证落定后的 HTML 与最终正文一致
    stopTailClock()
    tailTick.value += 1
  },
  { immediate: true },
)

onBeforeUnmount(stopTailClock)

const rendered = computed(() => {
  const tick = tailTick.value
  const streaming = props.streaming
  return blocks.value.map((block, index) => {
    const isTail = block.tail && streaming
    if (isTail) {
      if (tailHtmlAt !== tick) {
        tailHtml = renderHtml(block.text)
        tailHtmlAt = tick
      }
      return {
        key: `tail-${index}`,
        html: tailHtml,
        pending: true,
        openFence: block.openFence,
      }
    }
    const key = `done|${block.text}`
    let html = cache.get(key)
    if (html === undefined) {
      html = renderHtml(block.text)
      // 缓存只放稳定块，避免流式过程中缓存无限增长
      if (cache.size > 64) cache.clear()
      cache.set(key, html)
    }
    return {
      key: `${index}-${block.text.length}`,
      html,
      pending: false,
      openFence: block.openFence,
    }
  })
})

/** 未闭合代码块：给出明确的“正在生成”提示，而不是空白 */
const hasOpenFence = computed(() => blocks.value.some((block) => block.tail && block.openFence))
</script>

<template>
  <div class="markdown-body stream-markdown">
    <div
      v-for="block in rendered"
      :key="block.key"
      class="md-block"
      :class="{ 'md-block-pending': block.pending, 'md-block-code-open': block.openFence }"
      v-html="block.html"
    />
    <div v-if="hasOpenFence" class="md-placeholder">
      <span class="md-placeholder-dot" />
      代码块生成中…
    </div>
  </div>
</template>