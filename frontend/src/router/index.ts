import { createRouter, createWebHistory } from 'vue-router'

import ChatView from '@/views/ChatView.vue'
import DashboardView from '@/views/DashboardView.vue'
import EvalView from '@/views/EvalView.vue'
import SettingsView from '@/views/SettingsView.vue'
import TasksView from '@/views/TasksView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/chat', name: 'chat', component: ChatView, meta: { title: '智能问数' } },
    { path: '/dashboard', name: 'dashboard', component: DashboardView, meta: { title: '数据看板' } },
    { path: '/eval', name: 'eval', component: EvalView, meta: { title: '评估报告' } },
    { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '定时任务' } },
    { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置' } },
    { path: '/:pathMatch(.*)*', redirect: '/chat' },
  ],
})

export default router
