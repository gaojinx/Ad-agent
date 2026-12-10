import { createRouter, createWebHistory } from 'vue-router'

// 首屏只加载智能问数，其余页面按需加载，避免把 ECharts / AG Grid 打进首包
import ChatView from '@/views/ChatView.vue'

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

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/chat', name: 'chat', component: ChatView, meta: { title: '智能问数' } },
    { path: '/dashboard', name: 'dashboard', component: DashboardView, meta: { title: '数据看板' } },
    { path: '/eval', name: 'eval', component: EvalView, meta: { title: '评估报告' } },
    { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '定时任务' } },
    { path: '/skills', name: 'skills', component: SkillsView, meta: { title: '技能' } },
    { path: '/knowledge', name: 'knowledge', component: KnowledgeView, meta: { title: '知识库' } },
    { path: '/trash', name: 'trash', component: TrashView, meta: { title: '回收站' } },
    { path: '/settings', redirect: '/settings/model' },
    {
      path: '/settings/model',
      name: 'settings-model',
      component: SettingsView,
      meta: { title: 'AI 模型配置' },
    },
    {
      path: '/settings/datasource',
      name: 'settings-datasource',
      component: DataSourceView,
      meta: { title: '数据源' },
    },
    {
      path: '/settings/appearance',
      name: 'settings-appearance',
      component: AppearanceView,
      meta: { title: '外观设置' },
    },
    { path: '/settings/data', name: 'settings-data', component: DataView, meta: { title: '数据管理' } },
    { path: '/:pathMatch(.*)*', redirect: '/chat' },
  ],
})

export default router
