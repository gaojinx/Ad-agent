import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: [
      { find: '@', replacement: fileURLToPath(new URL('./src', import.meta.url)) },
      // 'element-plus' 根入口无法 tree-shaking（会整包进 vendor-element），
      // 精确匹配根入口，改到只转出所需 API 的本地模块；深路径（element-plus/es/...）不受影响
      {
        find: /^element-plus$/,
        replacement: fileURLToPath(new URL('./src/plugins/element-api.ts', import.meta.url)),
      },
    ],
  },
  server: {
    // 固定 IPv4：否则 localhost 会解析到 ::1，浏览器走 127.0.0.1 时连不上
    host: '127.0.0.1',
    port: 5173,
    // 开发态预热：提前把二级页面和重组件编译/预构建好，
    // 否则第一次点侧栏要现场转换模块，白等一两秒
    warmup: {
      clientFiles: [
        './src/layouts/AppLayout.vue',
        './src/views/DashboardView.vue',
        './src/views/MaterialsView.vue',
        './src/views/VideoStudioView.vue',
        './src/views/TasksView.vue',
        './src/views/SettingsView.vue',
        './src/views/DataSourceView.vue',
        './src/views/EvalView.vue',
        './src/views/SkillsView.vue',
        './src/views/KnowledgeView.vue',
        './src/views/TrashView.vue',
        './src/views/SessionsView.vue',
        './src/components/chat/AnswerCard.vue',
        './src/components/chat/ResultGrid.vue',
      ],
    },
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
  build: {
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        // 按库拆分长缓存：业务代码更新时不必重新下载 Vue / Element Plus / AG Grid
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('ag-grid')) return 'vendor-ag-grid'
          if (id.includes('echarts') || id.includes('zrender')) return 'vendor-echarts'
          if (id.includes('element-plus') || id.includes('@element-plus')) return 'vendor-element'
          if (id.includes('marked') || id.includes('dompurify')) return 'vendor-markdown'
          if (
            id.includes('@vue/') ||
            id.includes('/vue/') ||
            id.includes('vue-router') ||
            id.includes('pinia')
          ) {
            return 'vendor-vue'
          }
          return 'vendor'
        },
      },
    },
  },
})
