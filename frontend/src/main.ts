import { createApp } from 'vue'

import { createPinia } from 'pinia'

import App from './App.vue'
import { installElement } from './plugins/element'
import router from './router'
import { installHoverTip } from './utils/hoverTip'
import { installPopperOrigin } from './utils/popperOrigin'

import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/index.css'

const app = createApp(App).use(createPinia()).use(router)
// 全局兜底：未捕获的前端错误只记日志，不打断后续交互（控制台/错误上报可在此接入）
app.config.errorHandler = (error, _instance, info) => {
  // eslint-disable-next-line no-console
  console.error('[ad-agent] unhandled error:', error, info)
}
window.addEventListener('unhandledrejection', (event) => {
  // eslint-disable-next-line no-console
  console.error('[ad-agent] unhandled rejection:', event.reason)
})
// Element Plus 按需注册（组件与样式清单见 plugins/element.ts）
installElement(app)
app.mount('#app')
// 全局 hover 提示：原生 title 统一改为指针上方展示
installHoverTip()
// 详细气泡：出现时从鼠标落点由 70% 放大到 100%
installPopperOrigin()