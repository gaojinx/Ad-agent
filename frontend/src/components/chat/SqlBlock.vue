<script setup lang="ts">
import { ElMessage } from 'element-plus'

const props = defineProps<{ sql: string; invalid?: boolean }>()

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.sql)
    ElMessage.success('SQL 已复制')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}
</script>

<template>
  <div class="sql-block" :class="{ invalid }">
    <div class="sql-toolbar">
      <span class="sql-label">SQL</span>
      <el-button size="small" text @click="copy">复制</el-button>
    </div>
    <pre><code>{{ sql }}</code></pre>
  </div>
</template>
