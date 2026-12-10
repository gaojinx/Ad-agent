<script setup lang="ts">
import { computed } from 'vue'

import DOMPurify from 'dompurify'
import { marked } from 'marked'

import { translateMarkdownTables } from '@/constants/fieldLabels'

const props = defineProps<{ markdown: string }>()

marked.setOptions({ gfm: true, breaks: true })

const html = computed(() => {
  // 数字区间用全角波浪线，避免被 Markdown 当成删除线吃到数字
  const markdown = translateMarkdownTables(props.markdown).replace(
    /(\d)\s*~\s*(\d)/g,
    '$1～$2',
  )
  return DOMPurify.sanitize(marked.parse(markdown, { async: false }) as string)
})
</script>

<template>
  <div class="markdown-body" v-html="html" />
</template>
