import { readonly, ref, type Ref } from 'vue'

/** 与全局样式中的移动端断点保持一致 */
export const MOBILE_MEDIA_QUERY = '(max-width: 768px)'

const isMobile = ref(false)
let initialized = false

function ensureListener(): void {
  if (initialized) return
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
  initialized = true
  const media = window.matchMedia(MOBILE_MEDIA_QUERY)
  isMobile.value = media.matches
  const onChange = (event: MediaQueryListEvent): void => {
    isMobile.value = event.matches
  }
  if (typeof media.addEventListener === 'function') {
    media.addEventListener('change', onChange)
  } else if (typeof media.addListener === 'function') {
    // 旧版 Safari 只支持 addListener
    media.addListener(onChange)
  }
}

/** 全局共享的移动端视口判断（<= 768px），只在首个子组件挂载/初始化时注册一次监听 */
export function useIsMobile(): Readonly<Ref<boolean>> {
  ensureListener()
  return readonly(isMobile)
}