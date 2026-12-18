<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Component } from 'vue'

import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import { ElMessageBox } from 'element-plus'

import { dirtyUnsavedSources, unsavedScopes } from '@/composables/useUnsavedGuard'

import AccountView from '@/views/AccountView.vue'
import AppearanceView from '@/views/AppearanceView.vue'
import AuditView from '@/views/AuditView.vue'
import CreditReportView from '@/views/CreditReportView.vue'
import DataSourceView from '@/views/DataSourceView.vue'
import DataView from '@/views/DataView.vue'
import FeedbackView from '@/views/FeedbackView.vue'
import SessionsView from '@/views/SessionsView.vue'
import SettingsView from '@/views/SettingsView.vue'
import UsersView from '@/views/UsersView.vue'
import { useAuthStore } from '@/stores/auth'

type HubKey = 'personal' | 'ai-data' | 'users' | 'conversations'

interface TabDef {
  key: string
  label: string
  /** 页头说明：支持函数，便于带入实时配置文案 */
  description: string | (() => string)
  component: Component
  visible?: () => boolean
}

interface HubDef {
  title: string
  tabs: TabDef[]
}

const props = defineProps<{ hub: HubKey }>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

/** 设置中心按领域合并为 4 个页面；页签内仍复用原有设置页面组件 */
const HUBS: Record<HubKey, HubDef> = {
  personal: {
    title: '个人设置',
    tabs: [
      {
        key: 'appearance',
        label: '外观设置',
        description: '选择亮色、暗色或跟随系统的界面主题，选择后立即生效并保存在本地。',
        component: AppearanceView,
      },
      {
        key: 'account',
        label: '账号与积分',
        description: '查看当前账号的积分余额、本月用量与最近流水，管理登录密码。',
        component: AccountView,
        visible: () => authStore.authEnabled,
      },
    ],
  },
  'ai-data': {
    title: 'AI 与数据',
    tabs: [
      {
        key: 'model',
        label: 'AI 模型',
        description: '管理主模型、视觉/联网模型、兜底模型与联网搜索配置；保存后对新请求生效。',
        component: SettingsView,
      },
      {
        key: 'datasource',
        label: '数据源',
        description: '数据库连接、查询约束、巨量引擎 API、导入表与 MCP 服务配置；保存后对新请求生效。',
        component: DataSourceView,
      },
      {
        key: 'data',
        label: '数据管理',
        description: '通知推送、长期记忆、对话数据、API 访问令牌与本地缓存管理；清空类操作不可恢复。',
        component: DataView,
      },
    ],
  },
  users: {
    title: '用户与积分',
    tabs: [
      {
        key: 'users',
        label: '用户管理',
        description: () =>
          `仅超级管理员可管理账号与积分。1 积分 = ${authStore.tokensPerCredit.toLocaleString('zh-CN')} tokens（100 万 token = 100 积分），积分用完将无法使用 AI；模型可配置计费权重折算 tokens；超级管理员不限额度，用量照常记录。`,
        component: UsersView,
      },
      {
        key: 'credits',
        label: '月度积分报表',
        description: '按自然月汇总 AI 计费用量，按模型拆分调用次数、Token 与积分消耗（100 万 tokens = 100 积分）。',
        component: CreditReportView,
      },
    ],
  },
  conversations: {
    title: '对话与反馈',
    tabs: [
      {
        key: 'sessions',
        label: '全部会话',
        description: '全部账号的会话记录，只读；可按账号筛选并查看对话明细。',
        component: SessionsView,
      },
      {
        key: 'feedback',
        label: '回答反馈',
        description: '好评与点踩会作为正例/负例改进日报；给每条建议打标，可算出「建议可执行率」。',
        component: FeedbackView,
      },
      {
        key: 'audit',
        label: '操作审计',
        description: '所有写操作的审计记录：谁在什么时候对什么做了什么，支持按动作、用户名、路径与追踪码检索。',
        component: AuditView,
        visible: () => authStore.isAdmin,
      },
    ],
  },
}

const hubDef = computed<HubDef>(() => HUBS[props.hub] ?? HUBS.personal)
const tabs = computed(() => hubDef.value.tabs.filter((tab) => !tab.visible || tab.visible()))
const activeKey = computed(() => {
  const wanted = typeof route.query.tab === 'string' ? route.query.tab : ''
  return tabs.value.find((tab) => tab.key === wanted)?.key || tabs.value[0]?.key || ''
})
const activeTab = computed<TabDef | undefined>(
  () => tabs.value.find((tab) => tab.key === activeKey.value) ?? tabs.value[0],
)
const descriptionText = computed(() => {
  const tab = activeTab.value
  if (!tab) return ''
  return typeof tab.description === 'function' ? tab.description() : tab.description
})

/**
 * 只用 v-show 缓存「访问过的页签」：未访问的页签不挂载、不请求接口；
 * 访问过的页签保留组件实例与未保存输入，来回切换不丢表单状态。
 */
const visitedKeys = ref<string[]>([])
watch(
  activeKey,
  (key) => {
    if (key && !visitedKeys.value.includes(key)) visitedKeys.value.push(key)
  },
  { immediate: true },
)
const visitedTabs = computed(() =>
  tabs.value.filter((tab) => visitedKeys.value.includes(tab.key)),
)

/** 当前各页签的未保存状态（由子页 useUnsavedGuard 登记，用于圆点提示与统一离开确认） */
const dirtyTabSet = computed(() => unsavedScopes())

function tabIsDirty(key: string): boolean {
  return dirtyTabSet.value.has(key)
}

watch(
  dirtyTabSet,
  () => {
    void nextTick(scheduleMeasure)
  },
  { immediate: true },
)

onBeforeRouteLeave(async () => {
  const dirty = dirtyUnsavedSources()
  if (!dirty.length) return true
  const labels = dirty.map((item) => item.label).join('、')
  try {
    await ElMessageBox.confirm(
      `「${labels}」还有未保存的修改，离开后这些修改会丢失。确定离开设置页面吗？`,
      '有未保存的修改',
      {
        confirmButtonText: '离开页面',
        cancelButtonText: '继续编辑',
        type: 'warning',
        distinguishCancelAndClose: true,
      },
    )
    return true
  } catch {
    return false
  }
})

/** 页签高亮滑块：跟随当前页签的位置与尺寸滑动，四个设置中心共用同一套动画 */
const tabsEl = ref<HTMLElement | null>(null)
const indicator = ref({ left: 0, top: 0, width: 0, height: 0, ready: false })
let tabsObserver: ResizeObserver | null = null
let measureFrame = 0

function measureIndicator(): void {
  const container = tabsEl.value
  const activeButton = container?.querySelector<HTMLElement>('.settings-hub-tab.active')
  if (!container || !activeButton) {
    indicator.value.ready = false
    return
  }
  const containerRect = container.getBoundingClientRect()
  const buttonRect = activeButton.getBoundingClientRect()
  indicator.value = {
    left: buttonRect.left - containerRect.left - container.clientLeft,
    top: buttonRect.top - containerRect.top - container.clientTop,
    width: buttonRect.width,
    height: buttonRect.height,
    ready: true,
  }
}

function scheduleMeasure(): void {
  if (measureFrame) cancelAnimationFrame(measureFrame)
  measureFrame = requestAnimationFrame(() => {
    measureFrame = 0
    measureIndicator()
  })
}

const indicatorStyle = computed(() => ({
  width: `${indicator.value.width}px`,
  height: `${indicator.value.height}px`,
  transform: `translate3d(${indicator.value.left}px, ${indicator.value.top}px, 0)`,
  opacity: indicator.value.ready ? 1 : 0,
}))

watch(
  [tabs, activeKey],
  () => {
    void nextTick(scheduleMeasure)
  },
  { immediate: true },
)

onMounted(() => {
  scheduleMeasure()
  window.addEventListener('resize', scheduleMeasure)
  if (typeof document !== 'undefined' && document.fonts?.ready) {
    void document.fonts.ready.then(() => scheduleMeasure())
  }
})

watch(tabsEl, (el, prevEl) => {
  if (typeof ResizeObserver !== 'undefined' && !tabsObserver) {
    tabsObserver = new ResizeObserver(() => measureIndicator())
  }
  if (prevEl) tabsObserver?.unobserve(prevEl)
  if (el) {
    tabsObserver?.observe(el)
    scheduleMeasure()
  }
})

onBeforeUnmount(() => {
  tabsObserver?.disconnect()
  tabsObserver = null
  window.removeEventListener('resize', scheduleMeasure)
  if (measureFrame) cancelAnimationFrame(measureFrame)
})

function selectTab(key: string): void {
  if (key === activeKey.value) return
  void router.replace({
    path: route.path,
    query: { ...route.query, tab: key },
    hash: route.hash,
  })
}

function onTabKeydown(event: KeyboardEvent, index: number): void {
  const list = tabs.value
  if (!list.length) return
  let next = index
  if (event.key === 'ArrowRight') next = (index + 1) % list.length
  else if (event.key === 'ArrowLeft') next = (index - 1 + list.length) % list.length
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = list.length - 1
  else return
  event.preventDefault()
  const target = list[next]
  if (!target) return
  selectTab(target.key)
  void nextTick(() => {
    document.getElementById(`settings-tab-${props.hub}-${target.key}`)?.focus()
  })
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head settings-hub-head">
        <div class="page-title">
          <h1>{{ hubDef.title }}</h1>
          <p>{{ descriptionText }}</p>
        </div>
      </header>

      <div
        v-if="tabs.length > 1"
        ref="tabsEl"
        class="settings-hub-tabs"
        role="tablist"
        :aria-label="`${hubDef.title}分类`"
      >
        <span class="settings-hub-tab-indicator" :style="indicatorStyle" aria-hidden="true" />
        <button
          v-for="(tab, index) in tabs"
          :id="`settings-tab-${hub}-${tab.key}`"
          :key="tab.key"
          type="button"
          class="settings-hub-tab"
          :class="{ active: tab.key === activeKey, dirty: tabIsDirty(tab.key) }"
          role="tab"
          :aria-selected="tab.key === activeKey"
          :aria-controls="`settings-panel-${hub}`"
          :tabindex="tab.key === activeKey ? 0 : -1"
          :title="tabIsDirty(tab.key) ? '有未保存的修改' : undefined"
          :aria-label="tabIsDirty(tab.key) ? `${tab.label}（有未保存的修改）` : undefined"
          @click="selectTab(tab.key)"
          @keydown="onTabKeydown($event, index)"
        >
          {{ tab.label }}
          <span v-if="tabIsDirty(tab.key)" class="settings-tab-dirty-dot" aria-hidden="true" />
        </button>
      </div>

      <div
        :id="`settings-panel-${hub}`"
        class="settings-hub-panel"
        role="tabpanel"
        :aria-labelledby="tabs.length > 1 ? `settings-tab-${hub}-${activeKey}` : undefined"
      >
        <div
          v-for="tab in visitedTabs"
          :key="tab.key"
          class="settings-hub-pane"
          :class="{ 'is-active': tab.key === activeKey }"
          :inert="tab.key !== activeKey"
          :aria-hidden="tab.key !== activeKey ? 'true' : undefined"
        >
          <component :is="tab.component" />
        </div>
      </div>
    </div>
  </div>
</template>