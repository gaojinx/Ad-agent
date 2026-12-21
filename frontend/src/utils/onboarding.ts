/**
 * 新手指引触发状态。
 *
 * 账号体系开启时：登录接口返回 first_login=true（该账号第一次成功登录）后，
 * 在刷新页面前写一条 sessionStorage 待展示标记，主界面挂载时消费一次即失效；
 * “是否已看过”的权威状态存数据库偏好（onboarding_seen），换设备也不会重复弹。
 * 单机模式（未开启登录）同样按数据库偏好（绑定设备 ID）记录一次性展示。
 *
 * 注意：重新部署 / 后端重启不会重置展示状态；需要重看时走「重新查看新手引导」入口。
 */
const PENDING_KEY = 'ad-agent:onboarding-pending'

/** 登录/注册接口确认是账号首次登录：写入待展示标记（跨整页跳转保留） */
export function markOnboardingPending(userId: string): void {
  if (!userId) return
  try {
    window.sessionStorage.setItem(PENDING_KEY, userId)
  } catch {
    /* sessionStorage 不可用时忽略：新手指引属于增强体验，不阻塞登录 */
  }
}

/** 读取并立即清除待展示标记：只允许消费一次 */
export function consumeOnboardingPending(): string {
  try {
    const userId = window.sessionStorage.getItem(PENDING_KEY) ?? ''
    if (userId) window.sessionStorage.removeItem(PENDING_KEY)
    return userId
  } catch {
    return ''
  }
}