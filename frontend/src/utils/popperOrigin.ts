/**
 * 详细气泡（el-tooltip / el-popover 等 popper）从鼠标位置由 70% 放大到 100%。
 *
 * CSS 负责缩放与过渡，这里只做两件事：
 * 1. 记录最近一次鼠标坐标；
 * 2. 气泡进入出现动画时，把鼠标坐标换算成相对气泡的 transform-origin，
 *    写入 --popper-origin-x / --popper-origin-y。没有鼠标交互（如键盘聚焦）
 *    时清除变量，回落到按 placement 的默认原点。
 *
 * 注意：原点在每次“入场”开始时固定下来，入场动画期间不再跟随鼠标移动。
 * 否则贴边气泡被夹在视口边缘位置不动、原点却一直变，缩放过程中气泡会左右抖动。
 */

type Point = { x: number; y: number }

type EntryState = {
  /** 本次入场动画固定的鼠标落点；键盘触发时为 null */
  frozen: Point | null
  /** 是否处于某一次入场动画中 */
  active: boolean
  /** 是否已安排了逐帧校准 */
  raf: boolean
}

let lastPointer: Point | null = null
let installed = false
let attrObserver: MutationObserver | null = null
let addObserver: MutationObserver | null = null
const tracked = new WeakSet<Element>()
const normalized = new WeakSet<Element>()
const states = new WeakMap<Element, EntryState>()

function isEntering(el: Element): boolean {
  return (
    el.classList.contains('el-fade-in-linear-enter-from') ||
    el.classList.contains('el-fade-in-linear-enter-active')
  )
}

function getState(el: Element): EntryState {
  let state = states.get(el)
  if (!state) {
    state = { frozen: null, active: false, raf: false }
    states.set(el, state)
  }
  return state
}

/**
 * 同步入场状态：只有在一次新的入场开始时才捕获鼠标落点，
 * 后续动画帧以及鼠标移动都不会再改变它。
 */
function syncEntryState(el: HTMLElement): EntryState {
  const state = getState(el)
  const hidden = el.style.display === 'none'
  if (!isEntering(el) || hidden) {
    state.active = false
    return state
  }
  if (!state.active) {
    state.active = true
    state.frozen = lastPointer ? { x: lastPointer.x, y: lastPointer.y } : null
  }
  return state
}

/**
 * popper 定位写在 inline `transform: translate(x, y)` 上；而 `scale` 属性会连同
 * `transform` 里的位移一起缩放，导致气泡从左上方向外滑。把位移迁到独立的
 * `translate` 属性后，`translate` + `scale` 组合的位移不会被缩放，气泡就能
 * 原地围绕鼠标落点从 70% 放大到 100%。
 */
function normalizeTransform(el: HTMLElement): void {
  const raw = el.style.transform
  if (!raw) return
  if (!normalized.has(el) && !isEntering(el)) return
  try {
    const matrix = new DOMMatrixReadOnly(raw)
    if (matrix.a !== 1 || matrix.b !== 0 || matrix.c !== 0 || matrix.d !== 1) return
    normalized.add(el)
    el.style.translate = `${matrix.e}px ${matrix.f}px`
    el.style.removeProperty('transform')
  } catch {
    // 无法解析的 transform 保持原样，只影响本次动画位移
  }
}

function applyOrigin(el: HTMLElement): void {
  const state = syncEntryState(el)
  if (!state.active) return
  normalizeTransform(el)

  if (!state.frozen) {
    el.style.removeProperty('--popper-origin-x')
    el.style.removeProperty('--popper-origin-y')
    return
  }

  const rect = el.getBoundingClientRect()
  if (!rect.width || !rect.height) return

  // 气泡正处在 scale 动画中：getBoundingClientRect 返回的是缩放后的视觉矩形。
  // 用当前 scale 与 transform-origin 反推未缩放布局框的左上角，避免原点越算越偏。
  const style = getComputedStyle(el)
  const scale = Number.parseFloat(style.scale) || 1
  const [originX = rect.width / 2, originY = rect.height / 2] = style.transformOrigin
    .split(' ')
    .map((part) => Number.parseFloat(part))
  const layoutLeft = rect.left - originX * (1 - scale)
  const layoutTop = rect.top - originY * (1 - scale)

  const { frozen } = state
  const x = `${(frozen.x - layoutLeft).toFixed(1)}px`
  const y = `${(frozen.y - layoutTop).toFixed(1)}px`
  if (el.style.getPropertyValue('--popper-origin-x') !== x) {
    el.style.setProperty('--popper-origin-x', x)
  }
  if (el.style.getPropertyValue('--popper-origin-y') !== y) {
    el.style.setProperty('--popper-origin-y', y)
  }
}

function trackPopper(node: Element): void {
  if (!(node instanceof HTMLElement) || !node.classList.contains('el-popper') || tracked.has(node)) {
    return
  }
  tracked.add(node)
  // 同时监听 class 与 style：气泡插入瞬间先挂在 (0,0)，随后浮层定位会改写
  // transform: translate(x, y)，需要在那之后按最终位置重新换算鼠标原点。
  attrObserver?.observe(node, { attributes: true, attributeFilter: ['class', 'style'] })
  syncEntryState(node)
  normalizeTransform(node)
  applyOrigin(node)
  scheduleRefresh(node)
}

/** 入场动画期间逐帧校准：浮层可能先给出一版估算位置、下一帧再更新为最终位置 */
function scheduleRefresh(el: HTMLElement): void {
  const state = getState(el)
  if (state.raf) return
  state.raf = true
  requestAnimationFrame(() => {
    state.raf = false
    // 节点被移除、隐藏或动画已结束：停止逐帧校准，避免残留的无限 rAF 循环
    if (!el.isConnected) {
      state.active = false
      return
    }
    syncEntryState(el)
    if (!state.active) return
    normalizeTransform(el)
    applyOrigin(el)
    scheduleRefresh(el)
  })
}

function onPointer(event: Event): void {
  const e = event as MouseEvent
  if (typeof e.clientX !== 'number' || typeof e.clientY !== 'number') return
  lastPointer = { x: e.clientX, y: e.clientY }
}

function onKeydown(event: KeyboardEvent): void {
  // 键盘聚焦弹出的气泡没有鼠标落点，回落到按方向定位的动画原点
  if (!event.metaKey && !event.ctrlKey && !event.altKey) lastPointer = null
}

export function installPopperOrigin(): void {
  if (installed || typeof document === 'undefined') return
  installed = true

  attrObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      const el = mutation.target
      if (!(el instanceof HTMLElement)) continue
      syncEntryState(el)
      normalizeTransform(el)
      applyOrigin(el)
      if (getState(el).active) scheduleRefresh(el)
    }
  })

  document.querySelectorAll('.el-popper').forEach(trackPopper)

  addObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        if (!(node instanceof Element)) continue
        if (node.classList.contains('el-popper')) {
          trackPopper(node)
        } else {
          node.querySelectorAll('.el-popper').forEach(trackPopper)
        }
      }
      // 注：被移除的 popper 无需显式取消属性监听——MutationObserver 的注册记录
      // 挂在目标节点上，节点脱离文档后随节点一起被回收，不存在长期持有问题
    }
  })
  addObserver.observe(document.body, { childList: true, subtree: true })

  const capture = { capture: true, passive: true } as const
  document.addEventListener('pointermove', onPointer, capture)
  document.addEventListener('mousemove', onPointer, capture)
  document.addEventListener('mouseover', onPointer, capture)
  document.addEventListener('pointerdown', onPointer, capture)
  document.addEventListener('mousedown', onPointer, capture)
  document.addEventListener('click', onPointer, capture)
  document.addEventListener('keydown', onKeydown, true)
}