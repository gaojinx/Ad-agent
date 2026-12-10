<script setup lang="ts">
import AppLayout from '@/layouts/AppLayout.vue'
import { useHealthStore } from '@/stores/health'
import { useSkillsStore } from '@/stores/skills'

const healthStore = useHealthStore()
const skillsStore = useSkillsStore()

// 标签页标题固定为产品名，不随路由或任务状态变化
document.title = 'Ad Agent · 短视频投放数据分析'

// 技能标题供回答卡展示命中技能名；失败静默（AnswerCard 有名称兜底）
void skillsStore.load()
// 首次健康检查立即触发；后续由头部指示灯定时刷新
void healthStore.load()
</script>

<template>
  <AppLayout />
</template>
