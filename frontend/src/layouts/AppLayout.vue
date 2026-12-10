<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { useRoute } from 'vue-router'

import { DataAnalysis, Document, Search } from '@element-plus/icons-vue'

import AppHeader from '@/components/layout/AppHeader.vue'
import AppSider from '@/components/layout/AppSider.vue'
import ConversationPanel from '@/components/layout/ConversationPanel.vue'

/** 侧栏折叠状态持久化，刷新后保持 */
const COLLAPSE_KEY = 'ad-agent:sider-collapsed'

function loadCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSE_KEY) === '1'
  } catch {
    return false
  }
}

const collapsed = ref(loadCollapsed())
watch(collapsed, (value) => {
  try {
    window.localStorage.setItem(COLLAPSE_KEY, value ? '1' : '0')
  } catch {
    /* localStorage 不可用时忽略 */
  }
})
const panelCollapsed = ref(true)
const focusSection = ref<'search' | 'files' | 'summary' | null>(null)
const route = useRoute()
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
</script>

<template>
  <div class="app-layout">
    <!-- 左侧栏：通栏到底，logo 与开关内置 -->
    <AppSider :collapsed="collapsed" @toggle="collapsed = !collapsed" />
    <div class="app-right">
      <AppHeader />
      <div ref="bodyEl" class="app-body">
        <main class="app-main">
          <div class="page-stage">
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
              placement="top"
              :show-after="150"
              :hide-after="0"
            >
              <button class="rail-btn" :aria-label="item.title" @click="expandTo(item.key)">
                <el-icon :size="16"><component :is="item.icon" /></el-icon>
              </button>
            </el-tooltip>
          </div>
        </Transition>
      </div>
    </div>
  </div>
</template>
