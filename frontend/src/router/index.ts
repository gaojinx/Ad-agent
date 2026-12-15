import { createRouter, createWebHistory } from 'vue-router'

import { ElMessage } from 'element-plus'

// 首屏只加载智能问数，其余页面按需加载，避免把 ECharts / AG Grid 打进首包
import ChatView from '@/views/ChatView.vue'

import { useAuthStore } from '@/stores/auth'

const LoginView = () => import('@/views/LoginView.vue')
const DashboardView = () => import('@/views/DashboardView.vue')
const EvalView = () => import('@/views/EvalView.vue')
const TasksView = () => import('@/views/TasksView.vue')
const SkillsView = () => import('@/views/SkillsView.vue')
const KnowledgeView = () => import('@/views/KnowledgeView.vue')
const TrashView = () => import('@/views/TrashView.vue')
const SettingsView = () => import('@/views/SettingsView.vue')
const DataSourceView = () => import('@/views/DataSourceView.vue')
const AppearanceView = () => import('@/views/AppearanceView.vue')
const DataView = () => import('@/views/DataView.vue')
const FeedbackView = () => import('@/views/FeedbackView.vue')
const UsersView = () => import('@/views/UsersView.vue')
const SessionsView = () => import('@/views/SessionsView.vue')

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    /** 不需要登录的页面（登录页自身） */
    publicRoute?: boolean
    /** 独立整页渲染，不套侧栏/顶栏骨架 */
    blank?: boolean
    /** 仅管理员可访问 */
    adminOnly?: boolean
  }
}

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
    { path: '/chat', name: 'chat', component: ChatView, meta: { title: '智能问数' } },
    { path: '/dashboard', name: 'dashboard', component: DashboardView, meta: { title: '数据看板' } },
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
    { path: '/settings', redirect: '/settings/model' },
    {
      path: '/settings/model',
      name: 'settings-model',
      component: SettingsView,
      meta: { title: 'AI 模型配置', adminOnly: true },
    },
    {
      path: '/settings/datasource',
      name: 'settings-datasource',
      component: DataSourceView,
      meta: { title: '数据源', adminOnly: true },
    },
    {
      path: '/settings/appearance',
      name: 'settings-appearance',
      component: AppearanceView,
      meta: { title: '外观设置' },
    },
    {
      path: '/settings/data',
      name: 'settings-data',
      component: DataView,
      meta: { title: '数据管理', adminOnly: true },
    },
    {
      path: '/settings/feedback',
      name: 'settings-feedback',
      component: FeedbackView,
      meta: { title: '回答反馈', adminOnly: true },
    },
    {
      path: '/settings/users',
      name: 'settings-users',
      component: UsersView,
      meta: { title: '用户管理', adminOnly: true },
    },
    {
      path: '/settings/sessions',
      name: 'settings-sessions',
      component: SessionsView,
      meta: { title: '全部会话', adminOnly: true },
    },
    { path: '/:pathMatch(.*)*', redirect: '/chat' },
  ],
})

/** 登录校验与角色校验集中在这里，页面内不再各自判断 */
router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (!auth.configLoaded) await auth.loadConfig()

  // 后端未启用账号体系（本地单机模式）：全部放行
  if (!auth.authEnabled) return true
  if (to.meta.publicRoute) return true

  if (!auth.loggedIn || !auth.user) {
    const ok = await auth.refreshMe()
    if (!ok) {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }
  if (to.meta.adminOnly && !auth.isAdmin) {
    ElMessage.warning('该页面仅管理员可访问')
    return { path: '/chat' }
  }
  return true
})

router.afterEach((to) => {
  if (to.meta.title) document.title = `Ad Agent · ${to.meta.title}`
})

export default router
