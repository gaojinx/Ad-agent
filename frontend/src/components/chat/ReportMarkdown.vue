<script setup lang="ts">
import { computed } from 'vue'

import DOMPurify from 'dompurify'
import { marked } from 'marked'

const props = defineProps<{ markdown: string }>()

marked.setOptions({ gfm: true, breaks: true })

const html = computed(() => DOMPurify.sanitize(marked.parse(props.markdown, { async: false }) as string))
</script>

<template>
  <div class="markdown-body" v-html="html" />
</template>
