<script setup lang="ts">
import { computed } from 'vue'

import DOMPurify from 'dompurify'
import { marked } from 'marked'

import { translateMarkdownTables } from '@/constants/fieldLabels'

const props = defineProps<{ markdown: string }>()

marked.setOptions({ gfm: true, breaks: true })

const html = computed(() => {
  const markdown = translateMarkdownTables(props.markdown)
  return DOMPurify.sanitize(marked.parse(markdown, { async: false }) as string)
})
</script>

<template>
  <div class="markdown-body" v-html="html" />
</template>
