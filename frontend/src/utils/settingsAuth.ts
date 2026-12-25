import { ElMessageBox } from 'element-plus'

import { ApiError, setSettingsToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

/**
 * 单机模式开启 SETTINGS_TOKEN 鉴权且令牌无效时，弹窗收集令牌并允许重试一次；
 * 账号模式 401 交给登录失效流程。
 */
export async function handleSettingsAuthError(error: unknown): Promise<boolean> {
  if (!(error instanceof ApiError) || error.status !== 401) return false
  if (useAuthStore().authEnabled) return false
  try {
    const { value } = await ElMessageBox.prompt(
      '后端已开启设置访问鉴权（SETTINGS_TOKEN），请输入访问令牌后重试。令牌仅保存在当前标签页。',
      '需要访问令牌',
      {
        confirmButtonText: '确认',
        cancelButtonText: '取消',
        inputType: 'password',
        inputPlaceholder: 'X-Settings-Token',
      },
    )
    if (value?.trim()) {
      setSettingsToken(value.trim())
      return true
    }
  } catch {
    /* 用户取消 */
  }
  return false
}
