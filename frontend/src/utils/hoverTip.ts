/**
 * 全局 hover 提示：接管所有原生 title，改为跟随鼠标上方的统一提示。
 *
 * 原生 title 由浏览器绘制在指针下方且样式不可控。这里在首次 hover 时把
 * title 迁移到 data-tip 并移除原属性，之后统一用固定定位提示层绘制在指针
 * 上方；Vue 若更新了 title，会在下次 hover 时自动迁移新值。
 *
 * 动画原点只在本次显示开始时按鼠标位置计算一次并固定；后续 mousemove 只平移
 * 提示位置，不重写原点、不重复触发布局测量。贴边时提示被夹在视口边缘不动，
 * 若原点继续跟着鼠标变，缩放过程中提示会来回抖动。
 */

const SHOW_DELAY = 0
const GAP = 14
const EDGE = 8

let tip: HTMLDivElement | null = null
let textEl: HTMLSpanElement | null = null
let arrowEl: HTMLSpanElement | null = null
let timer: number | null = null
let activeEl: HTMLElement | null = null
let activeTitle = ''
let pointerX = 0
let pointerY = 0
let tipWidth = 0
let tipHeight = 0
let lastLeft = Number.NaN
let lastTop = Number.NaN
let lastPlacement = ''
let lastArrowLeft = Number.NaN
let installed = false

function ensureTip(): void {
  if (tip) return
  tip = document.createElement('div')
  tip.className = 'global-hover-tip'
  tip.setAttribute('role', 'tooltip')
  tip.dataset.placement = 'top'
  arrowEl = document.createElement('span')
  arrowEl.className = 'global-hover-tip__arrow'
  textEl = document.createElement('span')
  textEl.className = 'global-hover-tip__text'
  tip.append(arrowEl, textEl)
  document.body.appendChild(tip)
}

function measureTip(): void {
  if (!tip) return
  tip.style.visibility = 'hidden'
  tip.style.display = 'block'
  // offsetWidth/offsetHeight 取未缩放布局尺寸，避免 70% 入场动画影响定位测量
  tipWidth = tip.offsetWidth
  tipHeight = tip.offsetHeight
  lastLeft = Number.NaN
  lastTop = Number.NaN
  lastPlacement = ''
  lastArrowLeft = Number.NaN
}

/**
 * 定位提示。updateOrigin=true 仅在本次显示开始时调用一次，
 * 之后跟随鼠标（updateOrigin=false）只更新位置，不动动画原点。
 */
function place(updateOrigin: boolean): void {
  if (!tip || !tipWidth || !tipHeight) return

  let left = pointerX - tipWidth / 2
  left = Math.max(EDGE, Math.min(left, window.innerWidth - tipWidth - EDGE))
  left = Math.round(left)

  let top = pointerY - tipHeight - GAP
  let placement: 'top' | 'bottom' = 'top'
  if (top < EDGE) {
    // 指针太靠近顶部时翻到下方，避免提示被裁掉
    top = pointerY + GAP + 10
    placement = 'bottom'
  }
  top = Math.round(top)

  if (placement !== lastPlacement) {
    tip.dataset.placement = placement
    lastPlacement = placement
  }
  if (left !== lastLeft) {
    tip.style.left = `${left}px`
    lastLeft = left
  }
  if (top !== lastTop) {
    tip.style.top = `${top}px`
    lastTop = top
  }

  if (updateOrigin) {
    // 出现动画以鼠标落点为原点：由 70% 放大到 100%；本次显示期间保持固定
    tip.style.setProperty('--global-tip-origin-x', `${pointerX - left}px`)
    tip.style.setProperty('--global-tip-origin-y', `${pointerY - top}px`)
  }

  // 箭头始终指向鼠标横坐标，提示被左右夹紧时也不会偏
  const arrowLeft = Math.max(10, Math.min(pointerX - left, tipWidth - 10))
  if (arrowLeft !== lastArrowLeft) {
    tip.style.setProperty('--tip-arrow-left', `${Math.round(arrowLeft)}px`)
    lastArrowLeft = arrowLeft
  }
}

function show(): void {
  timer = null
  if (!activeEl || !activeTitle) return
  ensureTip()
  if (!tip || !textEl) return
  textEl.textContent = activeTitle
  measureTip()
  place(true)
  tip.style.visibility = 'visible'
}

function hide(): void {
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
  if (tip) {
    tip.style.display = 'none'
    tip.style.visibility = 'hidden'
  }
  tipWidth = 0
  tipHeight = 0
  activeEl = null
  activeTitle = ''
}

function readTitle(target: HTMLElement): string {
  // 原生 title 只在第一次出现时读取，之后从 data-tip 复用；
  // 若 Vue 重新写入了 title（值变化），这里会同步成最新文案。
  if (target.hasAttribute('title')) {
    const live = target.getAttribute('title')?.trim() ?? ''
    if (live) target.dataset.tip = live
    else delete target.dataset.tip
    target.removeAttribute('title')
    return live
  }
  return target.dataset.tip?.trim() ?? ''
}

function onOver(event: MouseEvent): void {
  const target = (event.target as Element | null)?.closest<HTMLElement>('[title], [data-tip]')
  if (!target) return
  const title = readTitle(target)
  if (!title) return
  if (target === activeEl) return

  hide()
  activeEl = target
  activeTitle = title
  pointerX = event.clientX
  pointerY = event.clientY
  timer = window.setTimeout(show, SHOW_DELAY)
}

function onOut(event: MouseEvent): void {
  if (!activeEl) return
  const related = event.relatedTarget as Node | null
  if (related && activeEl.contains(related)) return
  hide()
}

function onMove(event: MouseEvent): void {
  pointerX = event.clientX
  pointerY = event.clientY
  if (tip && tip.style.display === 'block' && activeEl) place(false)
}

export function installHoverTip(): void {
  if (installed || typeof document === 'undefined') return
  installed = true
  document.addEventListener('mouseover', onOver, true)
  document.addEventListener('mouseout', onOut, true)
  document.addEventListener('mousemove', onMove, { passive: true })
  document.addEventListener('mousedown', hide, true)
  document.addEventListener('scroll', hide, true)
  document.addEventListener(
    'keydown',
    (event) => {
      if (event.key === 'Escape') hide()
    },
    true,
  )
}