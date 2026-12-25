import { http } from './http'

/** 哔哩哔哩 MAPI OAuth 令牌状态（不回传明文令牌） */
export interface BilibiliTokenStatus {
  access_token_masked: string
  access_token_configured: boolean
  refresh_token_masked: string
  refresh_token_configured: boolean
  token_expires_at: string
  refresh_expires_at: string
  account_ids: string
  message?: string
  token_type?: string
  expires_in?: number
  scope?: string
}

export interface BilibiliAuthorizeUrlResult {
  authorize_url: string
  redirect_uri: string
  state: string
  scope: string
}

export interface BilibiliSubject {
  subject_type: number | string
  subject_id: number | string
  subject_name: string
}

export interface BilibiliAccount {
  account_id: number | string
  account_name: string
  account_role?: number | string
  subject_type?: number | string | null
  subject_id?: number | string | null
}

export interface BilibiliAccountsResult {
  subjects: BilibiliSubject[]
  accounts: BilibiliAccount[]
  count: number
  subject_type: string
  subject_id: string
}

/** 生成 B站 MAPI 授权链接（redirect_uri 需与应用后台配置完全一致） */
export async function createBilibiliAuthorizeUrl(payload: {
  state?: string
  scope?: string
  redirect_uri?: string
} = {}): Promise<BilibiliAuthorizeUrlResult> {
  const { data } = await http.post<BilibiliAuthorizeUrlResult>('/bilibili/oauth/url', payload)
  return data
}

/** 用授权码或完整回调 URL 换取访问令牌并保存 */
export async function exchangeBilibiliCode(code: string): Promise<BilibiliTokenStatus> {
  const { data } = await http.post<BilibiliTokenStatus>('/bilibili/oauth/exchange', { code })
  return data
}

/** 用 refresh_token 刷新访问令牌并保存 */
export async function refreshBilibiliToken(): Promise<BilibiliTokenStatus> {
  const { data } = await http.post<BilibiliTokenStatus>('/bilibili/oauth/refresh')
  return data
}

/** 读取当前令牌授权的主体与广告账户列表 */
export async function getBilibiliAccounts(): Promise<BilibiliAccountsResult> {
  const { data } = await http.get<BilibiliAccountsResult>('/bilibili/oauth/accounts')
  return data
}