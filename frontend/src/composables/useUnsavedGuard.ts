import { onBeforeUnmount, onMounted, reactive } from 'vue'

/**
 * 未保存表单保护的统一登记处：
 * - 各设置子页通过 useUnsavedGuard 登记「我是否有未保存修改」；
 * - 设置中心页签显示未保存圆点，离开整个设置页面时由一个统一的守卫汇总提醒，
 *   避免多个子页各自注册路由守卫导致重复弹窗；
 * - 每个登记项同时在 beforeunload 上做浏览器刷新/关闭提醒。
 */
export interface UnsavedSource {
  /** 对应设置中心页签 key（如 model / datasource / data） */
  scope: string
  /** 弹窗中展示的功能名称 */
  label: string
  isDirty: () => boolean
}

export const unsavedSources = reactive(new Map<number, UnsavedSource>())

let nextGuardId = 0

function collectDirtySources(): UnsavedSource[] {
  const dirty: UnsavedSource[] = []
  unsavedSources.forEach((source) => {
    try {
      if (source.isDirty()) dirty.push(source)
    } catch {
      // 组件卸载或状态切换瞬间的读取失败不视为未保存，避免误拦截离开
    }
  })
  return dirty
}

export function dirtyUnsavedSources(): UnsavedSource[] {
  return collectDirtySources()
}

export function unsavedScopes(): Set<string> {
  return new Set(collectDirtySources().map((source) => source.scope))
}

export function useUnsavedGuard(source: UnsavedSource): void {
  const id = ++nextGuardId
  let active = false

  const onBeforeUnload = (event: BeforeUnloadEvent): void => {
    try {
      if (!source.isDirty()) return
    } catch {
      return
    }
    event.preventDefault()
    event.returnValue = ''
  }

  onMounted(() => {
    unsavedSources.set(id, source)
    active = true
    window.addEventListener('beforeunload', onBeforeUnload)
  })

  onBeforeUnmount(() => {
    unsavedSources.delete(id)
    if (active) {
      window.removeEventListener('beforeunload', onBeforeUnload)
      active = false
    }
  })
}