import { createApp } from 'vue'

import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { createPinia } from 'pinia'

import App from './App.vue'
import router from './router'
import { installHoverTip } from './utils/hoverTip'

import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import 'ag-grid-community/styles/ag-grid.css'
import 'ag-grid-community/styles/ag-theme-quartz.css'
import './styles/index.css'

const app = createApp(App).use(createPinia()).use(router).use(ElementPlus, { locale: zhCn })
app.mount('#app')
// 全局 hover 提示：原生 title 统一改为指针上方展示
installHoverTip()
