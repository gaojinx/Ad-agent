/**
 * 全局 hover 提示：接管所有原生 title，改为跟随鼠标上方的统一提示。
 *
 * 原生 title 由浏览器绘制在指针下方且样式不可控。这里在首次 hover 时把
 * title 迁移到 data-tip 并移除原属性，之后统一用固定定位提示层绘制在指针
 * 上方；Vue 若更新了 title，会在下次 hover 时自动迁移新值。
 */

const SHOW_DELAY = 160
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

function place(): void {
  if (!tip) return
  tip.style.visibility = 'hidden'
  tip.style.display = 'block'
  const rect = tip.getBoundingClientRect()
  const width = rect.width
  const height = rect.height

  let left = pointerX - width / 2
  left = Math.max(EDGE, Math.min(left, window.innerWidth - width - EDGE))

  let top = pointerY - height - GAP
  let placement: 'top' | 'bottom' = 'top'
  if (top < EDGE) {
    // 指针太靠近顶部时翻到下方，避免提示被裁掉
    top = pointerY + GAP + 10
    placement = 'bottom'
  }
  tip.dataset.placement = placement
  tip.style.left = `${Math.round(left)}px`
  tip.style.top = `${Math.round(top)}px`

  // 箭头始终指向鼠标横坐标，提示被左右夹紧时也不会偏
  const arrowLeft = Math.max(10, Math.min(pointerX - left, width - 10))
  tip.style.setProperty('--tip-arrow-left', `${Math.round(arrowLeft)}px`)
  tip.style.visibility = 'visible'
}

function show(): void {
  timer = null
  if (!activeEl || !activeTitle) return
  ensureTip()
  if (!tip || !textEl) return
  textEl.textContent = activeTitle
  place()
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
  if (tip && tip.style.display === 'block' && activeEl) place()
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
