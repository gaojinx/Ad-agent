import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    // 固定 IPv4：否则 localhost 会解析到 ::1，浏览器走 127.0.0.1 时连不上
    host: '127.0.0.1',
    port: 5173,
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
