<script setup lang="ts">
import { computed } from 'vue'

import { ChatDotRound, DataAnalysis, DocumentChecked, Expand, Fold, Setting } from '@element-plus/icons-vue'
import { useRoute } from 'vue-router'

defineProps<{ collapsed: boolean }>()
const emit = defineEmits<{ (event: 'toggle'): void }>()

const route = useRoute()
const active = computed(() => route.path)
</script>

<template>
  <aside class="app-sider" :class="{ collapsed }">
    <div class="sider-head" :class="{ collapsed }">
      <div class="brand-mark" aria-label="Ad Agent">
        <svg viewBox="0 0 32 32" width="32" height="32" role="img" aria-hidden="true">
          <rect width="32" height="32" rx="8" fill="#1f2328" />
          <rect x="7" y="17" width="4" height="8" rx="1.5" fill="#e6edf3" />
          <rect x="14" y="12" width="4" height="13" rx="1.5" fill="#e6edf3" />
          <rect x="21" y="7" width="4" height="18" rx="1.5" fill="#4493f8" />
        </svg>
      </div>
      <span v-if="!collapsed" class="sider-brand">Ad Agent</span>
      <el-button v-if="!collapsed" text class="sider-toggle" title="收起侧栏" @click="emit('toggle')">
        <el-icon><Fold /></el-icon>
      </el-button>
    </div>

    <el-button v-if="collapsed" text class="sider-toggle rail" title="展开侧栏" @click="emit('toggle')">
      <el-icon><Expand /></el-icon>
    </el-button>

    <el-menu :default-active="active" :collapse="collapsed" router class="sider-menu">
      <el-menu-item index="/chat">
        <el-icon><ChatDotRound /></el-icon>
        <template #title>智能问数</template>
      </el-menu-item>
      <el-menu-item index="/dashboard">
        <el-icon><DataAnalysis /></el-icon>
        <template #title>
          <span class="menu-title">数据看板<el-tag size="small" effect="plain" class="soon-tag">规划中</el-tag></span>
        </template>
      </el-menu-item>
      <el-menu-item index="/eval">
        <el-icon><DocumentChecked /></el-icon>
        <template #title>
          <span class="menu-title">评估报告<el-tag size="small" effect="plain" class="soon-tag">规划中</el-tag></span>
        </template>
      </el-menu-item>
      <el-menu-item index="/settings">
        <el-icon><Setting /></el-icon>
        <template #title>设置</template>
      </el-menu-item>
    </el-menu>
  </aside>
</template>
