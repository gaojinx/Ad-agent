import { createRouter, createWebHistory } from 'vue-router'

import ChatView from '@/views/ChatView.vue'
import DashboardView from '@/views/DashboardView.vue'
import DataSourceView from '@/views/DataSourceView.vue'
import DataView from '@/views/DataView.vue'
import EvalView from '@/views/EvalView.vue'
import SettingsView from '@/views/SettingsView.vue'
import SkillsView from '@/views/SkillsView.vue'
import TasksView from '@/views/TasksView.vue'
import TrashView from '@/views/TrashView.vue'
import AppearanceView from '@/views/AppearanceView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/chat', name: 'chat', component: ChatView, meta: { title: '智能问数' } },
    { path: '/dashboard', name: 'dashboard', component: DashboardView, meta: { title: '数据看板' } },
    { path: '/eval', name: 'eval', component: EvalView, meta: { title: '评估报告' } },
    { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '定时任务' } },
    { path: '/skills', name: 'skills', component: SkillsView, meta: { title: '技能' } },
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
