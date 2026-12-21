import { onBeforeUnmount, ref, type Ref } from 'vue'

export interface CapsuleIndicatorState {
  left: number
  top: number
  width: number
  height: number
  ready: boolean
}

/**
 * 胶囊滑块切换指示器（全站统一的横条切换设计）。
 *
 * 使用方式：
 * 1. 容器 ref 绑定到分段胶囊容器（position: relative; border-radius: 999px）。
 * 2. 容器内放一个指示器元素，绑定 indicator 的宽高与 translate，并加 ready / moving class。
 * 3. 每个可选项带统一 class，选中项追加 active；切换时调用 measure + pulseIndicator。
 *
 * 与输入框「回答模式（思考强度）」、任务中心状态筛选、设置中心页签共用同一套测量与动效。
 */
export function useCapsuleIndicator(
  container: Ref<HTMLElement | null>,
  activeSelector: string,
) {
  const indicator = ref<CapsuleIndicatorState>({
    left: 0,
    top: 0,
    width: 0,
    height: 0,
    ready: false,
  })
  const pulse = ref(false)
  let observer: ResizeObserver | null = null
  let mutationObserver: MutationObserver | null = null
  let pulseTimer: number | undefined
  let measureFrame = 0

  function measure(): void {
    const capsule = container.value
    const active = capsule?.querySelector<HTMLElement>(activeSelector)
    if (!capsule || !active) {
      indicator.value = { ...indicator.value, ready: false }
      return
    }
    const capsuleRect = capsule.getBoundingClientRect()
    const activeRect = active.getBoundingClientRect()
    if (!capsuleRect.width || !activeRect.width) return
    let board: Omit<CapsuleIndicatorState, 'ready'>
    if (active.offsetParent === capsule) {
      // 优先使用布局尺寸（不受弹层/对话框缩放进入动画的 transform 影响）：
      // getBoundingClientRect 会带上祖先 scale，在 el-popover 打开动画中途测量会得到偏小的滑块。
      board = {
        left: active.offsetLeft,
        top: active.offsetTop,
        width: active.offsetWidth,
        height: active.offsetHeight,
      }
    } else {
      const style = window.getComputedStyle(capsule)
      const borderLeft = Number.parseFloat(style.borderLeftWidth) || 0
      const borderTop = Number.parseFloat(style.borderTopWidth) || 0
      board = {
        left: activeRect.left - capsuleRect.left - borderLeft,
        top: activeRect.top - capsuleRect.top - borderTop,
        width: activeRect.width,
        height: activeRect.height,
      }
    }
    indicator.value = { ...board, ready: indicator.value.ready }
    if (!indicator.value.ready) {
      window.requestAnimationFrame(() => {
        indicator.value = { ...board, ready: true }
      })
    }
  }

  function scheduleMeasure(): void {
    if (measureFrame) cancelAnimationFrame(measureFrame)
    measureFrame = window.requestAnimationFrame(() => {
      measureFrame = 0
      measure()
    })
  }

  function pulseIndicator(): void {
    pulse.value = false
    window.requestAnimationFrame(() => {
      pulse.value = true
      window.clearTimeout(pulseTimer)
      pulseTimer = window.setTimeout(() => {
        pulse.value = false
      }, 420)
    })
  }

  function disconnectObserver(): void {
    observer?.disconnect()
    observer = null
    mutationObserver?.disconnect()
    mutationObserver = null
  }

  function observe(): void {
    disconnectObserver()
    const el = container.value
    if (!el) return
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => measure())
      observer.observe(el)
    }
    if (typeof MutationObserver !== 'undefined') {
      // 数量角标、标签文案或按钮节点异步变化时（例如通知数量、回收站计数晚于弹层打开返回），
      // 容器自身宽度不变，ResizeObserver 不会触发；监听子节点与文本变化后重新测量滑块。
      mutationObserver = new MutationObserver(() => scheduleMeasure())
      mutationObserver.observe(el, {
        childList: true,
        subtree: true,
        characterData: true,
      })
    }
  }

  function cleanup(): void {
    disconnectObserver()
    if (measureFrame) cancelAnimationFrame(measureFrame)
    measureFrame = 0
    window.clearTimeout(pulseTimer)
  }

  onBeforeUnmount(cleanup)

  return {
    indicator,
    pulse,
    measure,
    scheduleMeasure,
    pulseIndicator,
    observe,
    disconnectObserver,
    cleanup,
  }
}