<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { Lock, Refresh, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { changePassword, getMyCredits, mfaDisable, mfaEnable, mfaSetup } from '@/api/auth'
import { ApiError } from '@/api/http'
import type { CreditLogItem, CreditMeResponse, MfaSetupResponse } from '@/api/types'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { formatCredits, formatTokens } from '@/utils/credits'
import { passwordPolicyError, passwordPolicyHint } from '@/utils/passwordPolicy'

const authStore = useAuthStore()

const data = ref<CreditMeResponse | null>(null)
const loading = ref(false)
const errorText = ref('')

const balance = computed(() => data.value?.balance ?? null)
const monthly = computed(() => data.value?.monthly)
const logs = computed(() => data.value?.logs ?? [])
const exempt = computed(() => authStore.creditsExempt || Boolean(balance.value?.exempt))
const creditAmountText = computed(() =>
  exempt.value ? '不限' : formatCredits(balance.value?.credits ?? authStore.credits),
)
const creditTokens = computed(() => balance.value?.balance_tokens ?? authStore.user?.credit_tokens ?? 0)
const usedCredits = computed(
  () => balance.value?.total_used_credits ?? authStore.user?.total_used_credits ?? 0,
)
const expired = computed(
  () => !exempt.value && Number(balance.value?.credits ?? authStore.credits) <= 0,
)
const lowBalance = computed(() => Boolean(balance.value?.low_balance) && !exempt.value)
const lowThreshold = computed(() => Number(balance.value?.low_balance_threshold_credits ?? 2))

function creditKindLabel(kind: CreditLogItem['kind']): string {
  if (kind === 'register') return '注册赠送'
  if (kind === 'deduct') return 'AI 消耗'
  return '积分分配'
}

async function load(): Promise<void> {
  if (!authStore.authEnabled || !authStore.loggedIn) return
  loading.value = true
  errorText.value = ''
  try {
    const next = await getMyCredits(20)
    data.value = next
    // 同步最新余额到 authStore（输入框积分拦截与对话扣费共用同一份数据）
    if (authStore.user) {
      authStore.user.credits = next.balance.credits
      authStore.user.credit_tokens = next.balance.balance_tokens
      authStore.user.credits_exempt = next.balance.exempt
      authStore.user.total_used_credits = next.balance.total_used_credits
    }
  } catch (error) {
    errorText.value = error instanceof Error ? error.message : '积分信息加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

/* ---------- 二次验证（TOTP） ---------- */
const mfaVisible = ref(false)
const mfaMode = ref<'setup' | 'disable'>('setup')
const mfaLoading = ref(false)
const mfaSaving = ref(false)
const mfaError = ref('')
const mfaCode = ref('')
const mfaData = ref<MfaSetupResponse | null>(null)
const mfaEnabled = computed(() => Boolean(authStore.user?.mfa_enabled))

async function openMfaSetup(): Promise<void> {
  if (mfaLoading.value) return
  mfaLoading.value = true
  mfaError.value = ''
  mfaData.value = null
  mfaCode.value = ''
  try {
    mfaData.value = await mfaSetup()
    mfaMode.value = 'setup'
    mfaVisible.value = true
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '生成二次验证密钥失败')
  } finally {
    mfaLoading.value = false
  }
}

function openMfaDisable(): void {
  mfaMode.value = 'disable'
  mfaError.value = ''
  mfaCode.value = ''
  mfaVisible.value = true
}

async function copyText(text: string, okMessage: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(okMessage)
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

async function submitMfa(): Promise<void> {
  if (mfaSaving.value) return
  mfaError.value = ''
  const code = mfaCode.value.trim()
  if (!/^\d{6}$/.test(code)) {
    mfaError.value = '请输入 6 位数字动态验证码'
    return
  }
  mfaSaving.value = true
  try {
    const updated =
      mfaMode.value === 'setup' ? await mfaEnable(code) : await mfaDisable(code)
    if (authStore.user) {
      authStore.user.mfa_enabled = Boolean(updated.mfa_enabled)
    }
    mfaVisible.value = false
    ElMessage.success(
      mfaMode.value === 'setup' ? '二次验证已开启，下次登录需要输入动态验证码' : '二次验证已关闭',
    )
  } catch (error) {
    mfaError.value =
      error instanceof ApiError ? error.message : error instanceof Error ? error.message : '操作失败'
  } finally {
    mfaSaving.value = false
  }
}

/* ---------- 修改密码 ---------- */
const pwdVisible = ref(false)
const pwdSaving = ref(false)
const pwdError = ref('')
const pwdForm = reactive({ oldPassword: '', newPassword: '', confirmPassword: '' })

function openPasswordDialog(): void {
  pwdForm.oldPassword = ''
  pwdForm.newPassword = ''
  pwdForm.confirmPassword = ''
  pwdError.value = ''
  pwdVisible.value = true
}

function formatDate(value: string): string {
  return String(value || '').replace('T', ' ').slice(0, 16) || '—'
}

async function logoutAllDevices(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '退出全部设备后，当前账号在所有浏览器/设备上的登录态都会失效，需要重新登录。确定继续吗？',
      '退出全部设备',
      { type: 'warning', confirmButtonText: '退出全部设备', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await authStore.logoutAllDevices()
    ElMessage.success('已退出全部设备，请重新登录')
    window.location.replace('/login')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '操作失败')
  }
}

async function submitPasswordChange(): Promise<void> {
  if (pwdSaving.value) return
  pwdError.value = ''
  if (!pwdForm.oldPassword) {
    pwdError.value = '请输入原密码'
    return
  }
  const policyError = passwordPolicyError(pwdForm.newPassword, {
    minLength: authStore.passwordMinLength,
    requireComplexity: authStore.passwordRequireComplexity,
  })
  if (policyError) {
    pwdError.value = policyError
    return
  }
  if (pwdForm.newPassword !== pwdForm.confirmPassword) {
    pwdError.value = '两次输入的新密码不一致'
    return
  }
  if (pwdForm.newPassword === pwdForm.oldPassword) {
    pwdError.value = '新密码不能与原密码相同'
    return
  }
  pwdSaving.value = true
  try {
    await changePassword(pwdForm.oldPassword, pwdForm.newPassword)
    pwdVisible.value = false
    ElMessage.success('密码已修改，请用新密码重新登录')
    authStore.clearSession()
    window.location.replace('/login?reason=password-changed')
  } catch (error) {
    pwdError.value =
      error instanceof ApiError ? error.message : error instanceof Error ? error.message : '修改密码失败'
  } finally {
    pwdSaving.value = false
  }
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>账号与积分</h1>
          <p>查看当前账号的积分余额、本月用量与最近流水，管理登录密码与登录态</p>
        </div>
        <div class="page-actions">
          <el-button
            v-if="authStore.authEnabled && authStore.loggedIn"
            :loading="loading"
            @click="load"
          >
            <el-icon><Refresh /></el-icon>刷新
          </el-button>
        </div>
      </header>

      <section v-if="!authStore.authEnabled" class="settings-card">
        <p class="account-empty">单机模式下无需登录，未启用账号与积分体系。</p>
      </section>

      <template v-else>
        <!-- 强制改密：账号仍在用初始/弱口令，改密前业务接口已被后端拦截 -->
        <section v-if="authStore.user?.must_change_password" class="settings-card security-card">
          <div class="security-alert">
            <span class="security-icon">
              <el-icon :size="18"><WarningFilled /></el-icon>
            </span>
            <div class="security-text">
              <strong>必须修改密码后才能继续使用</strong>
              <p>当前账号仍在使用默认/弱口令，改密前除账号设置外的功能已被暂时停用；修改密码后需重新登录。</p>
            </div>
            <el-button type="warning" plain @click="openPasswordDialog">修改密码</el-button>
          </div>
        </section>

        <section class="settings-card">
          <div class="settings-card-head">
            <h2>我的积分</h2>
            <span class="muted">
              1 积分 = {{ authStore.tokensPerCredit.toLocaleString('zh-CN') }} tokens · 超级管理员不限额度但用量照常记录
            </span>
          </div>

          <p v-if="errorText" class="account-warn">{{ errorText }}</p>

          <div class="credit-summary">
            <div class="credit-stat primary" :class="{ exempt, empty: expired }">
              <span class="stat-label">可用积分</span>
              <strong class="stat-value">{{ creditAmountText }}</strong>
              <span v-if="!exempt" class="stat-sub">≈ {{ formatTokens(creditTokens) }} tokens</span>
              <span v-else class="stat-sub">超级管理员不限额度</span>
            </div>
            <div class="credit-stat">
              <span class="stat-label">本月已用（{{ monthly?.month || '—' }}）</span>
              <strong class="stat-value small">
                {{ formatCredits(monthly?.spent_credits ?? 0) }} 积分
              </strong>
              <span class="stat-sub">
                {{ monthly?.calls ?? 0 }} 次调用 · {{ formatTokens(monthly?.spent_tokens ?? 0) }} tokens
                <template v-if="monthly?.by_model?.length">
                  · {{ monthly.by_model[0].model }} 为主
                </template>
              </span>
            </div>
            <div class="credit-stat">
              <span class="stat-label">累计已用</span>
              <strong class="stat-value small">{{ formatCredits(usedCredits) }} 积分</strong>
              <span class="stat-sub">{{ exempt ? '用量照常记录' : '历史合计' }}</span>
            </div>
          </div>

          <p v-if="expired" class="account-warn">
            积分已用完，AI 对话已被停用，请联系超级管理员分配积分。
          </p>
          <p v-else-if="lowBalance" class="account-warn">
            积分余额偏低（剩余不足 {{ lowThreshold }} 积分），建议联系超级管理员及时分配。
          </p>

          <h3 class="account-section-title">最近积分流水</h3>
          <ul v-if="logs.length" class="credit-log-list account-logs">
            <li v-for="item in logs" :key="item.id" class="credit-log-item">
              <div class="credit-log-main">
                <span class="credit-log-kind" :class="item.kind">{{ creditKindLabel(item.kind) }}</span>
                <span class="credit-log-note" :title="item.note">{{ item.note || '—' }}</span>
              </div>
              <div class="credit-log-side">
                <span class="credit-log-delta" :class="item.delta_credits >= 0 ? 'plus' : 'minus'">
                  {{ item.delta_credits >= 0 ? '+' : '' }}{{ formatCredits(item.delta_credits) }}
                </span>
                <span class="credit-log-time">{{ (item.created_at || '').slice(5, 16) }}</span>
              </div>
            </li>
          </ul>
          <p v-else-if="!loading" class="credit-pop-empty">暂无积分流水</p>
        </section>

        <section class="settings-card">
          <div class="settings-card-head">
            <h2>账号信息</h2>
            <span class="muted">登录密码与账号安全</span>
          </div>
          <div class="account-profile">
            <RoleAvatar
              :name="authStore.displayName"
              :role="authStore.user?.role ?? 'user'"
              :size="40"
            />
            <div class="profile-main">
              <strong>{{ authStore.displayName }}</strong>
              <span>{{ authStore.roleLabel || '普通用户' }}</span>
              <span class="account-meta muted">
                <template v-if="authStore.user?.last_login_at">
                  上次登录 {{ formatDate(authStore.user.last_login_at) }} ·
                </template>
                <template v-if="authStore.user?.created_at">
                  注册于 {{ formatDate(authStore.user.created_at) }}
                </template>
              </span>
            </div>
            <div class="account-profile-actions">
              <el-button :icon="Lock" @click="openPasswordDialog">修改密码</el-button>
              <el-button type="danger" plain @click="logoutAllDevices">退出全部设备</el-button>
            </div>
          </div>
        </section>

        <section class="settings-card">
          <div class="settings-card-head">
            <h2>二次验证（MFA）</h2>
            <el-tag :type="mfaEnabled ? 'success' : 'info'" size="small" effect="light">
              {{ mfaEnabled ? '已开启' : '未开启' }}
            </el-tag>
          </div>
          <div class="account-profile">
            <div class="profile-main">
              <strong>手机验证器动态验证码</strong>
              <span>
                开启后登录时除密码与图形验证码外，还需输入 Google Authenticator、微软验证器等生成的 6 位动态验证码；验证码每 30 秒刷新。
              </span>
            </div>
            <el-button v-if="!mfaEnabled" type="primary" :loading="mfaLoading" @click="openMfaSetup">
              开启二次验证
            </el-button>
            <el-button v-else type="warning" plain @click="openMfaDisable">关闭二次验证</el-button>
          </div>
        </section>
      </template>
    </div>

    <el-dialog v-model="pwdVisible" title="修改密码" width="400px" append-to-body>
      <el-form label-position="top" @submit.prevent="submitPasswordChange">
        <el-form-item label="原密码">
          <el-input
            v-model="pwdForm.oldPassword"
            type="password"
            show-password
            autocomplete="current-password"
            placeholder="请输入当前密码"
          />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input
            v-model="pwdForm.newPassword"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="passwordPolicyHint({ minLength: authStore.passwordMinLength, requireComplexity: authStore.passwordRequireComplexity })"
          />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input
            v-model="pwdForm.confirmPassword"
            type="password"
            show-password
            autocomplete="new-password"
            placeholder="请再次输入新密码"
            @keyup.enter="submitPasswordChange"
          />
        </el-form-item>
      </el-form>
      <p v-if="pwdError" class="pwd-error">{{ pwdError }}</p>
      <p class="pwd-hint">修改成功后当前登录会失效，需要用新密码重新登录。</p>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" :loading="pwdSaving" @click="submitPasswordChange">确认修改</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="mfaVisible"
      :title="mfaMode === 'setup' ? '开启二次验证' : '关闭二次验证'"
      width="460px"
      append-to-body
    >
      <template v-if="mfaMode === 'setup' && mfaData">
        <p class="pwd-hint">
          在手机验证器 App（Google Authenticator / 微软验证器 / 1Password 等）中选择「添加账号 → 输入设置密钥」，或手动输入下面的密钥：
        </p>
        <div class="mfa-secret-box">
          <strong>{{ mfaData.manual_entry_key }}</strong>
          <el-button link type="primary" size="small" @click="copyText(mfaData.secret, '密钥已复制')">
            复制密钥
          </el-button>
        </div>
        <p class="pwd-hint">
          高级方式：复制 otpauth 链接生成二维码扫码。
          <el-button
            link
            type="primary"
            size="small"
            @click="copyText(mfaData.otpauth_uri, 'otpauth 链接已复制')"
          >
            复制 otpauth 链接
          </el-button>
        </p>
        <el-form label-position="top" @submit.prevent="submitMfa">
          <el-form-item label="输入手机验证器当前显示的 6 位验证码">
            <el-input
              v-model="mfaCode"
              size="large"
              maxlength="6"
              inputmode="numeric"
              autocomplete="one-time-code"
              placeholder="例如 123456"
              @keyup.enter="submitMfa"
            />
          </el-form-item>
        </el-form>
      </template>
      <template v-else>
        <p class="pwd-hint">关闭二次验证后，登录只需要密码与图形验证码。请输入手机验证器当前的 6 位验证码确认：</p>
        <el-form label-position="top" @submit.prevent="submitMfa">
          <el-form-item label="动态验证码">
            <el-input
              v-model="mfaCode"
              size="large"
              maxlength="6"
              inputmode="numeric"
              autocomplete="one-time-code"
              placeholder="请输入 6 位动态验证码"
              @keyup.enter="submitMfa"
            />
          </el-form-item>
        </el-form>
      </template>
      <p v-if="mfaError" class="pwd-error">{{ mfaError }}</p>
      <template #footer>
        <el-button @click="mfaVisible = false">取消</el-button>
        <el-button
          :type="mfaMode === 'setup' ? 'primary' : 'warning'"
          :loading="mfaSaving"
          @click="submitMfa"
        >
          {{ mfaMode === 'setup' ? '确认开启' : '确认关闭' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.mfa-secret-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  margin: 8px 0 10px;
  border-radius: 10px;
  border: 1px dashed var(--border, #d7dce5);
  background: var(--surface-2, #f7f9fc);
  font-family: Consolas, monospace;
  letter-spacing: 0.08em;
  word-break: break-all;
}

.security-card {
  border-color: rgba(245, 158, 11, 0.32);
  background:
    linear-gradient(90deg, rgba(245, 158, 11, 0.09), transparent 70%),
    var(--panel);
}

.security-alert {
  display: flex;
  align-items: center;
  gap: 14px;
}

.security-icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 11px;
  color: #b45309;
  background: rgba(245, 158, 11, 0.16);
}

[data-theme='dark'] .security-icon {
  color: #fbbf24;
}

.security-text {
  flex: 1;
  min-width: 0;
}

.security-text strong {
  display: block;
  font-size: 14px;
  color: var(--text);
}

.security-text p {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
}

.credit-summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.credit-stat {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px 18px;
  border-radius: 12px;
  border: 1px solid var(--border);
  background: var(--surface-2, rgba(127, 127, 127, 0.06));
  min-width: 0;
}

.credit-stat.primary {
  border-color: rgba(245, 158, 11, 0.32);
  background: rgba(245, 158, 11, 0.1);
}

.credit-stat.primary.exempt {
  border-color: rgba(139, 92, 246, 0.3);
  background: rgba(139, 92, 246, 0.1);
}

.credit-stat.primary.empty {
  border-color: rgba(239, 68, 68, 0.32);
  background: rgba(239, 68, 68, 0.09);
}

.stat-label {
  font-size: 12px;
  color: var(--muted);
}

.stat-value {
  font-size: 28px;
  font-weight: 700;
  line-height: 1.15;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.stat-value.small {
  font-size: 19px;
}

.stat-sub {
  font-size: 11px;
  line-height: 1.5;
  color: var(--muted);
  overflow-wrap: anywhere;
}

.account-warn {
  margin: 12px 0 0;
  padding: 9px 12px;
  border-radius: 9px;
  font-size: 12px;
  line-height: 1.55;
  color: #b91c1c;
  background: rgba(239, 68, 68, 0.09);
  border: 1px solid rgba(239, 68, 68, 0.24);
}

.account-section-title {
  margin: 20px 0 6px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.account-logs {
  max-height: 360px;
}

.account-logs .credit-log-item {
  padding: 9px 2px;
}

.account-meta {
  font-size: 12px;
}

.account-profile-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.account-profile {
  display: flex;
  align-items: center;
  gap: 14px;
}

.profile-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.profile-main strong {
  font-size: 14px;
  color: var(--text);
}

.profile-main span {
  font-size: 12px;
  color: var(--muted);
}

.account-empty {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}

@media (max-width: 760px) {
  .credit-summary {
    grid-template-columns: 1fr;
  }

  .security-alert {
    flex-wrap: wrap;
  }
}
</style>