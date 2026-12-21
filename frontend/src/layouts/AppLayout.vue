<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useRoute, useRouter } from 'vue-router'

import { DataAnalysis, Document, Search } from '@element-plus/icons-vue'

import AppHeader from '@/components/layout/AppHeader.vue'
import AppSider from '@/components/layout/AppSider.vue'
import CommandPalette from '@/components/layout/CommandPalette.vue'
import ConversationPanel from '@/components/layout/ConversationPanel.vue'
import OnboardingTour from '@/components/tour/OnboardingTour.vue'
import { useIsMobile } from '@/composables/useIsMobile'
import { useAuthStore } from '@/stores/auth'
import { usePreferencesStore } from '@/stores/preferences'
import { consumeOnboardingPending } from '@/utils/onboarding'

/** 侧栏折叠状态：数据库按账号保存，切换账号/换浏览器都能保持 */
const preferences = usePreferencesStore()
const collapsed = computed(() => Boolean(preferences.prefs.sider_collapsed))
function toggleCollapsed(): void {
  preferences.set({ sider_collapsed: !collapsed.value })
}
const panelCollapsed = ref(true)
const focusSection = ref<'search' | 'files' | 'summary' | null>(null)
const route = useRoute()
const isMobile = useIsMobile()
const authStore = useAuthStore()
/** 新手指引：仅账号首次成功登录后展示一次；单机模式按偏好展示一次，重新部署不再重复弹出 */
const showOnboarding = ref(false)

function dismissOnboarding(): void {
  preferences.set({ onboarding_seen: true })
  showOnboarding.value = false
}

/** 设置页 / 手册 / 命令面板里的「重新查看新手引导」入口 */
function onStartOnboardingEvent(): void {
  showOnboarding.value = true
}
/** 移动端左侧栏为抽屉形态：独立于桌面端的折叠态，默认收起 */
const siderOpen = ref(false)

function onSiderToggle(): void {
  if (isMobile.value) {
    siderOpen.value = false
    return
  }
  toggleCollapsed()
}

// 移动端切换页面后自动收起抽屉，避免遮挡新页面
watch(
  () => route.fullPath,
  () => {
    siderOpen.value = false
    if (isMobile.value) panelCollapsed.value = true
  },
)

// 从移动端宽度拉回桌面端时，清掉抽屉状态
watch(isMobile, (mobile) => {
  if (!mobile) siderOpen.value = false
})
// 对话面板只与聊天页相关，其他路由不渲染
const showPanel = computed(() => route.path === '/chat')

type PanelSection = 'search' | 'files' | 'summary'

const railItems: { key: PanelSection; title: string; icon: typeof Search }[] = [
  { key: 'search', title: '搜索对话', icon: Search },
  { key: 'files', title: '相关文件', icon: Document },
  { key: 'summary', title: '任务摘要', icon: DataAnalysis },
]

function expandTo(key: PanelSection): void {
  // 拖拽结束后的 click 事件不触发展开
  if (dragMoved) {
    dragMoved = false
    return
  }
  focusSection.value = key
  panelCollapsed.value = false
}

/* 胶囊垂直拖拽 */
const capsuleEl = ref<HTMLElement | null>(null)
const bodyEl = ref<HTMLElement | null>(null)
const capsuleTop = ref<number | null>(null) // null = 默认垂直居中
const capsuleDragging = ref(false)
let dragMoved = false
let dragStartY = 0
let dragStartTop = 0

function onCapsulePointerDown(event: PointerEvent): void {
  if (event.button !== 0) return
  dragMoved = false
  dragStartY = event.clientY
  dragStartTop = capsuleEl.value ? capsuleEl.value.getBoundingClientRect().top : 0
  window.addEventListener('pointermove', onCapsulePointerMove)
  window.addEventListener('pointerup', onCapsulePointerUp)
}

function onCapsulePointerMove(event: PointerEvent): void {
  const delta = event.clientY - dragStartY
  if (!capsuleDragging.value) {
    if (Math.abs(delta) < 4) return
    capsuleDragging.value = true
  }
  dragMoved = true
  event.preventDefault()
  const body = bodyEl.value
  const capsule = capsuleEl.value
  if (!body || !capsule) return
  const bodyRect = body.getBoundingClientRect()
  const top = dragStartTop + delta - bodyRect.top
  capsuleTop.value = Math.max(8, Math.min(top, bodyRect.height - capsule.offsetHeight - 8))
}

function onCapsulePointerUp(): void {
  window.removeEventListener('pointermove', onCapsulePointerMove)
  window.removeEventListener('pointerup', onCapsulePointerUp)
  window.setTimeout(() => {
    capsuleDragging.value = false
  }, 0)
}

/* ---------- 页面切换：空闲预取 + 超过 140ms 才显示骨架 ---------- */
const router = useRouter()
// 骨架只在“真的要等”时出现：低于 140ms 的切换直接跳过，不闪一下白块
const SHOW_SKELETON_AFTER = 140
const routeLoading = ref(false)
let skeletonTimer: number | null = null
let pendingPath = ''

function clearSkeletonTimer(): void {
  if (skeletonTimer !== null) {
    window.clearTimeout(skeletonTimer)
    skeletonTimer = null
  }
}

const stopBeforeEach = router.beforeEach((to, from) => {
  if (to.path === from.path) return
  pendingPath = to.path
  clearSkeletonTimer()
  skeletonTimer = window.setTimeout(() => {
    // 期间如果已经切到别的页面，骨架只服务最新那次
    if (pendingPath === to.path) routeLoading.value = true
  }, SHOW_SKELETON_AFTER)
})

const stopAfterEach = router.afterEach(() => {
  clearSkeletonTimer()
  routeLoading.value = false
  pendingPath = ''
})

const stopError = router.onError(() => {
  clearSkeletonTimer()
  routeLoading.value = false
  pendingPath = ''
})

onMounted(() => {
  window.addEventListener('ad-agent:start-onboarding', onStartOnboardingEvent)
  // 壳挂好后再预取二级页面，不抢首屏接口的带宽
  void import('@/router').then((mod) => mod.prefetchRoutes())
  const pendingUserId = consumeOnboardingPending()
  if (authStore.authEnabled) {
    const userId = authStore.user?.id || ''
    const seen = Boolean(preferences.prefs.onboarding_seen)
    const firstLoginPending = Boolean(pendingUserId && userId && pendingUserId === userId && !seen)
    if (firstLoginPending) {
      showOnboarding.value = true
    }
  } else if (!preferences.prefs.onboarding_seen) {
    showOnboarding.value = true
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('ad-agent:start-onboarding', onStartOnboardingEvent)
  // 拖拽中途卸载（如会话过期切走布局）：清理挂在 window 上的 pointer 监听
  window.removeEventListener('pointermove', onCapsulePointerMove)
  window.removeEventListener('pointerup', onCapsulePointerUp)
  clearSkeletonTimer()
  stopBeforeEach()
  stopAfterEach()
  stopError()
})
</script>

<template>
  <div class="app-layout" :class="{ 'is-mobile': isMobile }">
    <!-- 移动端左侧栏抽屉遮罩 -->
    <Transition name="sider-mask">
      <div v-if="isMobile && siderOpen" class="sider-mask" aria-hidden="true" @click="siderOpen = false" />
    </Transition>
    <!-- 左侧栏：通栏到底，logo 与开关内置；移动端改为抽屉 -->
    <AppSider
      :collapsed="isMobile ? false : collapsed"
      :mobile-open="isMobile && siderOpen"
      @toggle="onSiderToggle"
      @close="siderOpen = false"
    />
    <div class="app-right">
      <AppHeader :show-panel="showPanel" @open-sider="siderOpen = true" @open-panel="panelCollapsed = false" />
      <div ref="bodyEl" class="app-body">
        <main class="app-main">
          <div class="page-stage">
            <Transition name="page-fade">
              <div v-if="routeLoading" class="page-skeleton" aria-busy="true" aria-live="polite">
                <span class="page-skeleton-title" />
                <span v-for="row in 4" :key="row" class="page-skeleton-line" :style="{ width: `${92 - row * 11}%` }" />
              </div>
            </Transition>
            <RouterView v-slot="{ Component, route: currentRoute }">
              <Transition name="page-fade">
                <!-- 智能问数页缓存实例：历史消息的 AG Grid / Markdown 解析
                     只在首次挂载执行，切换页面回来瞬时恢复，不再整页重建。
                     实测（10 组历史消息，dev）：切回 732ms -> 90ms -->
                <KeepAlive :include="['ChatView']">
                  <component :is="Component" :key="currentRoute.path" />
                </KeepAlive>
              </Transition>
            </RouterView>
          </div>
        </main>
        <!-- 移动端右侧面板抽屉遮罩 -->
        <Transition name="sider-mask">
          <div
            v-if="showPanel && isMobile && !panelCollapsed"
            class="panel-mask"
            aria-hidden="true"
            @click="panelCollapsed = true"
          />
        </Transition>
        <aside v-if="showPanel" class="app-panel" :class="{ collapsed: panelCollapsed }">
          <ConversationPanel
            v-if="!panelCollapsed"
            class="panel-inner"
            :focus-section="focusSection"
            @collapse="panelCollapsed = true"
          />
        </aside>
        <!-- 折叠态：胶囊悬浮按钮，点击展开面板 -->
        <Transition name="capsule">
          <div
            v-if="showPanel && panelCollapsed"
            ref="capsuleEl"
            class="panel-capsule"
            :class="{ dragging: capsuleDragging }"
            :style="capsuleTop !== null ? { top: `${capsuleTop}px`, transform: 'none' } : undefined"
            @pointerdown="onCapsulePointerDown"
          >
            <el-tooltip
              v-for="item in railItems"
              :key="item.key"
              :content="item.title"
              placement="left"
              :show-after="0"
              :hide-after="0"
              :enterable="false"
            >
              <button class="rail-btn" :aria-label="item.title" @click="expandTo(item.key)">
                <el-icon :size="16"><component :is="item.icon" /></el-icon>
              </button>
            </el-tooltip>
          </div>
        </Transition>
      </div>
    </div>
    <Teleport to="body">
      <OnboardingTour v-if="showOnboarding" @close="dismissOnboarding" />
      <CommandPalette />
    </Teleport>
  </div>
</template>
