import { createRouter, createWebHistory } from 'vue-router'

import { routeLoading } from './progress'

// 首屏只加载智能问数，其余页面按需加载，避免把 ECharts / AG Grid 打进首包
import ChatView from '@/views/ChatView.vue'

import { useAuthStore } from '@/stores/auth'
import { usePreferencesStore } from '@/stores/preferences'

const LoginView = () => import('@/views/LoginView.vue')
const DashboardView = () => import('@/views/DashboardView.vue')
const MaterialsView = () => import('@/views/MaterialsView.vue')
const VideoStudioView = () => import('@/views/VideoStudioView.vue')
const EvalView = () => import('@/views/EvalView.vue')
const TasksView = () => import('@/views/TasksView.vue')
const SkillsView = () => import('@/views/SkillsView.vue')
const KnowledgeView = () => import('@/views/KnowledgeView.vue')
const TrashView = () => import('@/views/TrashView.vue')
const SettingsHubView = () => import('@/views/SettingsHubView.vue')
const ManualView = () => import('@/views/ManualView.vue')
const ShareView = () => import('@/views/ShareView.vue')
const ReviewView = () => import('@/views/ReviewView.vue')
const ErrorView = () => import('@/views/ErrorView.vue')

/**
 * 空闲预取：登录后的壳一挂好，就把所有二级页面的 chunk 悄悄下好。
 * 用户点侧栏时模块已经在内存里，切换只剩渲染时间（首屏仍然只加载智能问数）。
 */
const IDLE_VIEWS: Array<() => Promise<unknown>> = [
  DashboardView,
  MaterialsView,
  VideoStudioView,
  EvalView,
  TasksView,
  SkillsView,
  KnowledgeView,
  TrashView,
  SettingsHubView,
  ManualView,
]

let prefetched = false

export function prefetchRoutes(): void {
  if (prefetched) return
  prefetched = true
  const run = (): void => {
    // 逐个串行：并发十几个请求会和应用自身的首屏接口抢带宽，反而更慢
    void IDLE_VIEWS.reduce<Promise<unknown>>(
      (chain, load) => chain.then(load).catch(() => undefined),
      Promise.resolve(),
    )
  }
  const idle = (window as Window & { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number })
    .requestIdleCallback
  if (typeof idle === 'function') idle(run, { timeout: 2500 })
  else window.setTimeout(run, 1200)
}

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    /** 不需要登录的页面（登录页自身） */
    publicRoute?: boolean
    /** 独立整页渲染，不套侧栏/顶栏骨架 */
    blank?: boolean
    /** 仅管理员及以上可访问 */
    adminOnly?: boolean
    /** 仅超级管理员可访问（用户管理与积分分配） */
    superAdminOnly?: boolean
  }
}

export { routeLoading }

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    {
      path: '/login',
      name: 'login',
      component: LoginView,
      meta: { title: '登录', publicRoute: true, blank: true },
    },
    {
      path: '/share/:token',
      name: 'share',
      component: ShareView,
      meta: { title: '分享报告', publicRoute: true, blank: true },
    },
    {
      path: '/review/:token',
      name: 'review',
      component: ReviewView,
      meta: { title: '视频审片', publicRoute: true, blank: true },
    },
    {
      path: '/403',
      name: 'forbidden',
      component: ErrorView,
      props: {
        code: '403',
        title: '无权访问该页面',
        description: '当前账号没有访问该页面的权限。',
      },
      meta: { title: '无权访问', publicRoute: true, blank: true },
    },
    {
      path: '/404',
      name: 'not-found-page',
      component: ErrorView,
      props: {
        code: '404',
        title: '页面不存在',
        description: '这个地址可能已失效、被移动，或者链接输入有误。',
      },
      meta: { title: '页面不存在', publicRoute: true, blank: true },
    },
    { path: '/chat', name: 'chat', component: ChatView, meta: { title: '智能问数' } },
    { path: '/dashboard', name: 'dashboard', component: DashboardView, meta: { title: '数据看板' } },
    { path: '/materials', name: 'materials', component: MaterialsView, meta: { title: '素材分析' } },
    {
      path: '/video-studio',
      name: 'video-studio',
      component: VideoStudioView,
      meta: { title: '视频工坊' },
    },
    {
      path: '/eval',
      name: 'eval',
      component: EvalView,
      meta: { title: '评估报告', adminOnly: true },
    },
    { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '定时任务' } },
    { path: '/skills', name: 'skills', component: SkillsView, meta: { title: '技能' } },
    {
      path: '/knowledge',
      name: 'knowledge',
      component: KnowledgeView,
      meta: { title: '知识库', adminOnly: true },
    },
    { path: '/trash', name: 'trash', component: TrashView, meta: { title: '回收站', adminOnly: true } },
    { path: '/manual', name: 'manual', component: ManualView, meta: { title: '使用手册' } },
    { path: '/settings', redirect: '/settings/personal' },
    {
      path: '/settings/personal',
      name: 'settings-personal',
      component: SettingsHubView,
      props: { hub: 'personal' },
      meta: { title: '个人设置' },
    },
    {
      path: '/settings/ai-data',
      name: 'settings-ai-data',
      component: SettingsHubView,
      props: { hub: 'ai-data' },
      meta: { title: 'AI 与数据', adminOnly: true, superAdminOnly: true },
    },
    {
      path: '/settings/users',
      name: 'settings-users',
      component: SettingsHubView,
      props: { hub: 'users' },
      meta: { title: '用户与积分', adminOnly: true, superAdminOnly: true },
    },
    {
      path: '/settings/conversations',
      name: 'settings-conversations',
      component: SettingsHubView,
      props: { hub: 'conversations' },
      meta: { title: '对话与反馈', adminOnly: true },
    },
    {
      path: '/settings/ops',
      name: 'settings-ops',
      component: () => import('@/views/OpsView.vue'),
      meta: { title: '运营看板', adminOnly: true },
    },
    // 旧地址全部保留重定向，已有书签、消息里的链接与代码跳转继续有效
    {
      path: '/settings/appearance',
      name: 'settings-appearance',
      redirect: (to) => ({ path: '/settings/personal', query: { ...to.query, tab: 'appearance' }, hash: to.hash }),
    },
    {
      path: '/settings/account',
      name: 'settings-account',
      redirect: (to) => ({ path: '/settings/personal', query: { ...to.query, tab: 'account' }, hash: to.hash }),
    },
    {
      path: '/settings/model',
      name: 'settings-model',
      redirect: (to) => ({ path: '/settings/ai-data', query: { ...to.query, tab: 'model' }, hash: to.hash }),
    },
    {
      path: '/settings/datasource',
      name: 'settings-datasource',
      redirect: (to) => ({ path: '/settings/ai-data', query: { ...to.query, tab: 'datasource' }, hash: to.hash }),
    },
    {
      path: '/settings/data',
      name: 'settings-data',
      redirect: (to) => ({ path: '/settings/ai-data', query: { ...to.query, tab: 'data' }, hash: to.hash }),
    },
    {
      path: '/settings/feedback',
      name: 'settings-feedback',
      redirect: (to) => ({ path: '/settings/conversations', query: { ...to.query, tab: 'feedback' }, hash: to.hash }),
    },
    {
      path: '/settings/credits-report',
      name: 'settings-credits-report',
      redirect: (to) => ({ path: '/settings/users', query: { ...to.query, tab: 'credits' }, hash: to.hash }),
    },
    {
      path: '/settings/sessions',
      name: 'settings-sessions',
      redirect: (to) => ({ path: '/settings/conversations', query: { ...to.query, tab: 'sessions' }, hash: to.hash }),
    },
    { path: '/:pathMatch(.*)*', name: 'not-found', component: ErrorView, props: { code: '404', title: '页面不存在', description: '这个地址可能已失效、被移动，或者链接输入有误。' }, meta: { title: '页面不存在', publicRoute: true, blank: true } },
  ],
})

/** 登录校验与角色校验集中在这里，页面内不再各自判断 */
router.beforeEach(async (to, from) => {
  if (to.path !== from.path) routeLoading.value = true
  const auth = useAuthStore()
  const preferences = usePreferencesStore()
  if (!auth.configLoaded) await auth.loadConfig()

  // 后端未启用账号体系（本地单机模式）：全部放行，但仍加载该设备的数据库偏好
  if (!auth.authEnabled) {
    await preferences.load()
    return true
  }
  if (to.meta.publicRoute) return true

  // 首次进入、本地缓存未核对，或访问角色受限页面时，一律以服务端 /auth/me 为准：
  // 账号信息不再落 localStorage，旧版本残留的 role=admin 不会导致误判
  // 同一页面内仅切换 query（例如设置中心切换页签）不重复拉取 /auth/me，避免页签切换出现网络延迟
  const samePathTabSwitch = to.path === from.path
  const roleGated = Boolean(to.meta.adminOnly || to.meta.superAdminOnly)
  if (!auth.loggedIn || !auth.user || !auth.sessionValidated || (roleGated && !samePathTabSwitch)) {
    const ok = await auth.refreshMe()
    if (!ok) {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }
  // 账号资料确认后再加载账号偏好（主题/回答模式/看板筛选/新手引导等）
  preferences.reset(auth.user?.id || '')
  await preferences.load()
  // 初始/临时密码仅作提醒（顶栏展示「建议改密」），不强制改密、不拦截跳转
  if (to.meta.superAdminOnly && !auth.isSuperAdmin) {
    return { path: '/403', query: { from: to.fullPath, need: 'super_admin' } }
  }
  if (to.meta.adminOnly && !auth.isAdmin) {
    return { path: '/403', query: { from: to.fullPath, need: 'admin' } }
  }
  return true
})

router.afterEach((to) => {
  routeLoading.value = false
  if (to.meta.title) document.title = `Ad Agent · ${to.meta.title}`
})

router.onError(() => {
  routeLoading.value = false
})

export default router
