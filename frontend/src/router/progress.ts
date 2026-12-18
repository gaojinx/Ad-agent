import { ref } from 'vue'

/** 路由切换期间的顶部细进度条状态（懒加载页面 chunk 时给出即时反馈） */
export const routeLoading = ref(false)
