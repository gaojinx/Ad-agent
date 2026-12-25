<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppLayout from '@/layouts/AppLayout.vue'
import { routeLoading } from '@/router/progress'
import { useAuthStore } from '@/stores/auth'
import { useHealthStore } from '@/stores/health'
import { usePreferencesStore } from '@/stores/preferences'
import { useSkillsStore } from '@/stores/skills'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const healthStore = useHealthStore()
const skillsStore = useSkillsStore()
const preferences = usePreferencesStore()

// 路由尚未匹配（登录校验进行中）或登录页：都不套侧栏骨架，
// 否则骨架里的会话/任务请求会在登录页抢先发出并弹 401 提示
const blank = computed(() => Boolean(route.meta.blank) || route.matched.length === 0)
const showLayout = computed(
  () => !blank.value && (!authStore.authEnabled || authStore.loggedIn),
)

// 会话过期（任意接口 401）：跳登录页并带上当前地址，避免停留在白屏。
watch(
  () => authStore.loggedIn,
  (loggedIn) => {
    if (!authStore.authEnabled || loggedIn || blank.value) return
    void router.replace({ path: '/login', query: { redirect: route.fullPath } })
  },
)

// 通用设置：减少动画（跟随偏好或系统 prefers-reduced-motion），作用于全站过渡与动效
const applyReducedMotion = (): void => {
  const manual = preferences.prefs.reduced_motion === true
  const system =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  document.documentElement.classList.toggle('reduce-motion', manual || system)
}
watch(() => preferences.prefs.reduced_motion, applyReducedMotion, { immediate: true })
if (typeof window.matchMedia === 'function') {
  window.matchMedia('(prefers-reduced-motion: reduce)').addEventListener?.('change', applyReducedMotion)
}

// 标签页标题固定为产品名，不随路由或任务状态变化
document.title = 'Ad Agent · 短视频投放数据分析'

onMounted(async () => {
  await authStore.loadConfig()
  // 未登录时不要触发业务接口，避免 401 与登录页互相打断
  if (authStore.authEnabled && !authStore.loggedIn) return
  // 技能标题供回答卡展示命中技能名；失败静默（AnswerCard 有名称兜底）
  void skillsStore.load()
  // 首次健康检查立即触发；后续由头部指示灯定时刷新
  void healthStore.load()
})
</script>

<template>
  <div v-if="routeLoading" class="route-progress" aria-hidden="true"><span /></div>
  <RouterView v-if="blank" />
  <AppLayout v-else-if="showLayout" />
</template>

<style scoped>
.route-progress {
  position: fixed;
  inset: 0 0 auto 0;
  z-index: 9999;
  height: 2px;
  overflow: hidden;
  pointer-events: none;
}
.route-progress span {
  display: block;
  width: 40%;
  height: 100%;
  background: linear-gradient(90deg, transparent, #4493f8 40%, #7cc4ff);
  animation: route-progress-slide 0.9s ease-in-out infinite;
}
@keyframes route-progress-slide {
  0% {
    transform: translateX(-100%);
  }
  100% {
    transform: translateX(350%);
  }
}
</style>
