<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createOrg,
  createUser,
  deleteOrg,
  deleteUser,
  getCreditLogs,
  getOrgs,
  grantCredits,
  listUsers,
  renameOrg,
  resetUserMfa,
  updateUser,
} from '@/api/auth'
import { ApiError } from '@/api/http'
import type { AuthRole, AuthUser, CreditLogItem, OrgItem } from '@/api/types'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { passwordPolicyError, passwordPolicyHint } from '@/utils/passwordPolicy'
import { ROLE_LABELS, ROLE_OPTIONS, formatCredits, formatTokens } from '@/utils/credits'

const authStore = useAuthStore()

const items = ref<AuthUser[]>([])
const loading = ref(false)
const saving = ref(false)
const errorText = ref('')

/* ---------------- 新建用户 ---------------- */
const createVisible = ref(false)
const createForm = reactive({
  username: '',
  password: '',
  role: 'user' as AuthRole,
  orgId: 'default',
  initialCredits: 0,
})
const orgs = ref<OrgItem[]>([])
const orgVisible = ref(false)
const orgName = ref('')
const orgSaving = ref(false)
const orgManageVisible = ref(false)

function openOrgManage(): void {
  orgManageVisible.value = true
}

async function renameOrgItem(org: OrgItem): Promise<void> {
  let nextName = ''
  try {
    const result = await ElMessageBox.prompt(
      `输入新的组织名称（2~32 个字符）`,
      `重命名组织 · ${org.name}`,
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: org.name,
        inputValidator: (value: string) =>
          value.trim().length >= 2 && value.trim().length <= 32 ? true : '组织名称需为 2~32 个字符',
      },
    )
    nextName = result.value.trim()
  } catch {
    return
  }
  try {
    orgs.value = await renameOrg(org.id, nextName)
    ElMessage.success('组织名称已更新')
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

async function removeOrgItem(org: OrgItem): Promise<void> {
  if (org.user_count > 0) {
    ElMessage.warning('该组织下仍有用户，请先在用户表中调整成员的所属组织')
    return
  }
  try {
    await ElMessageBox.confirm(`删除组织「${org.name}」？删除后不可恢复。`, '删除组织', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    orgs.value = await deleteOrg(org.id)
    ElMessage.success('组织已删除')
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

async function resetMfa(user: AuthUser): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `重置「${user.username}」的二次验证？重置后对方登录不再需要动态验证码，可重新在「账号与积分」开启。`,
      '重置二次验证',
      { type: 'warning', confirmButtonText: '重置', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await resetUserMfa(user.id)
    ElMessage.success('二次验证已重置')
    await load()
    if (isSelf(user)) await authStore.refreshMe()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

function orgLabel(id: string | undefined): string {
  return orgs.value.find((item) => item.id === (id || 'default'))?.name || '默认组织'
}

function openOrgDialog(): void {
  orgName.value = ''
  orgVisible.value = true
}

async function submitOrg(): Promise<void> {
  if (orgSaving.value) return
  const name = orgName.value.trim()
  if (name.length < 2) {
    ElMessage.warning('组织名称至少 2 个字符')
    return
  }
  orgSaving.value = true
  try {
    orgs.value = await createOrg(name)
    orgVisible.value = false
    ElMessage.success(`组织「${name}」已创建`)
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    orgSaving.value = false
  }
}

/* ---------------- 重置密码 ---------------- */
const passwordVisible = ref(false)
const passwordTarget = ref<AuthUser | null>(null)
const newPassword = ref('')

/* ---------------- 分配积分 ---------------- */
const grantVisible = ref(false)
const grantTarget = ref<AuthUser | null>(null)
const grantForm = reactive({
  mode: 'add' as 'add' | 'deduct',
  amount: 10 as number,
  note: '',
})
const QUICK_CREDITS = [10, 50, 100, 500, 1000]

/* ---------------- 积分明细 ---------------- */
const logsVisible = ref(false)
const logsTarget = ref<AuthUser | null>(null)
const logsLoading = ref(false)
const logs = ref<CreditLogItem[]>([])

const canManage = computed(() => authStore.authEnabled && authStore.isSuperAdmin)
const isSelf = (user: AuthUser): boolean => user.id === authStore.user?.id
const superAdminCount = computed(
  () => items.value.filter((item) => item.role === 'super_admin' && item.status === 'active').length,
)
const adminCount = computed(
  () => items.value.filter((item) => item.role === 'admin' && item.status === 'active').length,
)
const userCount = computed(() => items.value.filter((item) => item.role === 'user').length)

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return error instanceof Error ? error.message : '操作失败'
}

async function load(): Promise<void> {
  if (!canManage.value) return
  loading.value = true
  errorText.value = ''
  try {
    const [users, orgList] = await Promise.all([listUsers(), getOrgs()])
    items.value = users
    orgs.value = orgList
  } catch (error) {
    errorText.value = messageOf(error)
  } finally {
    loading.value = false
  }
}

/** 初始口令自动生成：12 位大小写字母加数字，排除易混字符。 */
function randomPassword(): string {
  const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789'
  const buffer = new Uint32Array(12)
  crypto.getRandomValues(buffer)
  return Array.from(buffer, (value) => chars[value % chars.length]).join('')
}

function regeneratePassword(): void {
  createForm.password = randomPassword()
}

function openCreate(): void {
  createForm.username = ''
  createForm.password = randomPassword()
  createForm.role = 'user'
  createForm.orgId = orgs.value[0]?.id || 'default'
  createForm.initialCredits = 10
  createVisible.value = true
}

async function submitCreate(): Promise<void> {
  if (saving.value) return
  const username = createForm.username.trim()
  if (username.length < 2) {
    ElMessage.warning('用户名至少 2 个字符')
    return
  }
  if (createForm.password.length < 6) {
    ElMessage.warning(
      passwordPolicyError(createForm.password, {
        minLength: authStore.passwordMinLength,
        requireComplexity: authStore.passwordRequireComplexity,
      }) || '初始密码不符合要求',
    )
    return
  }
  const initial = Number(createForm.initialCredits || 0)
  if (!Number.isFinite(initial) || initial < 0) {
    ElMessage.warning('初始积分不能为负数')
    return
  }
  saving.value = true
  try {
    await createUser({
      username,
      password: createForm.password,
      role: createForm.role,
      org_id: createForm.orgId || 'default',
      initial_credits: initial > 0 ? initial : undefined,
    })
    createVisible.value = false
    ElMessage.success(
      initial > 0 ? `已创建用户 ${username}，并分配 ${initial} 积分` : `已创建用户 ${username}`,
    )
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    saving.value = false
  }
}

/** 修改角色：三种身份（普通用户 / 管理员 / 超级管理员），仅超级管理员可操作 */
async function changeRole(user: AuthUser, nextRole: AuthRole): Promise<void> {
  if (nextRole === user.role) return
  if (isSelf(user)) {
    ElMessage.warning('当前登录账号的角色不可自行修改')
    return
  }
  if (user.role === 'super_admin' && superAdminCount.value <= 1) {
    ElMessage.warning('至少保留一个启用状态的超级管理员')
    return
  }
  const tipMap: Record<AuthRole, string> = {
    super_admin: `将「${user.username}」设为超级管理员？超级管理员可管理所有用户、积分与系统配置，AI 不限额度但用量照常记录。`,
    admin: `将「${user.username}」设为管理员？管理员可做日常运营（知识库、技能、任务、反馈与会话查看），不能改模型/API Key、数据源连接、MCP 和任务脚本，也不能分配积分。`,
    user: `将「${user.username}」设为普通用户？该账号仅能使用自己的会话与数据，需要消耗积分。`,
  }
  try {
    await ElMessageBox.confirm(tipMap[nextRole], '修改角色', {
      type: 'warning',
      confirmButtonText: '确认',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await updateUser(user.id, { role: nextRole })
    ElMessage.success(`角色已更新为「${ROLE_LABELS[nextRole]}」`)
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

async function changeOrg(user: AuthUser, orgId: string): Promise<void> {
  if (!orgId || orgId === (user.org_id || 'default')) return
  try {
    await ElMessageBox.confirm(
      `将「${user.username}」调整到组织「${orgLabel(orgId)}」？管理员只能查看本组织成员的会话、任务与用户。`,
      '调整所属组织',
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await updateUser(user.id, { org_id: orgId })
    ElMessage.success(`所属组织已更新为「${orgLabel(orgId)}」`)
    await load()
    if (isSelf(user)) await authStore.refreshMe()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

async function toggleStatus(user: AuthUser): Promise<void> {
  if (isSelf(user)) {
    ElMessage.warning('不能禁用当前登录账号')
    return
  }
  const nextStatus = user.status === 'disabled' ? 'active' : 'disabled'
  if (nextStatus === 'disabled' && user.role === 'super_admin' && superAdminCount.value <= 1) {
    ElMessage.warning('至少保留一个启用状态的超级管理员')
    return
  }
  if (nextStatus === 'disabled') {
    try {
      await ElMessageBox.confirm(
        `禁用「${user.username}」后该账号立即下线，已签发的登录令牌同时失效。`,
        '禁用账号',
        { type: 'warning', confirmButtonText: '禁用', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
  }
  try {
    await updateUser(user.id, { status: nextStatus })
    ElMessage.success(nextStatus === 'disabled' ? '账号已禁用' : '账号已恢复')
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

function openPassword(user: AuthUser): void {
  passwordTarget.value = user
  newPassword.value = ''
  passwordVisible.value = true
}

async function submitPassword(): Promise<void> {
  const target = passwordTarget.value
  if (!target || saving.value) return
  const policyError = passwordPolicyError(newPassword.value, {
    minLength: authStore.passwordMinLength,
    requireComplexity: authStore.passwordRequireComplexity,
  })
  if (policyError) {
    ElMessage.warning(policyError)
    return
  }
  saving.value = true
  const self = isSelf(target)
  try {
    await updateUser(target.id, { password: newPassword.value })
    passwordVisible.value = false
    if (self) {
      // 改的是当前登录账号：后端已让旧令牌失效，清掉本地登录态并整页回到登录页，
      // 用新密码重新登录（整页重载可彻底丢弃上一个会话的内存状态）
      authStore.clearSession()
      window.location.replace('/login?reason=password-changed')
      return
    }
    ElMessage.success(`已重置 ${target.username} 的密码，其旧登录态已失效`)
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    saving.value = false
  }
}

async function remove(user: AuthUser): Promise<void> {
  if (isSelf(user)) {
    ElMessage.warning('不能删除当前登录账号')
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除「${user.username}」后该账号立即失效，其会话与记忆数据将不可再访问。`,
      '删除用户',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteUser(user.id)
    ElMessage.success('用户已删除')
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  }
}

/* ---------------- 分配积分 ---------------- */
function openGrant(user: AuthUser): void {
  grantTarget.value = user
  grantForm.mode = 'add'
  grantForm.amount = 100
  grantForm.note = ''
  grantVisible.value = true
}

function pickQuick(value: number): void {
  grantForm.amount = value
}

async function submitGrant(): Promise<void> {
  const target = grantTarget.value
  if (!target || saving.value) return
  const amount = Number(grantForm.amount)
  if (!Number.isFinite(amount) || amount <= 0) {
    ElMessage.warning('请输入大于 0 的积分数量')
    return
  }
  if (amount > 1_000_000) {
    ElMessage.warning('单次分配不能超过 1,000,000 积分')
    return
  }
  const signed = grantForm.mode === 'add' ? amount : -amount
  const tokens = Math.round(amount * authStore.tokensPerCredit)
  try {
    await ElMessageBox.confirm(
      grantForm.mode === 'add'
        ? `给「${target.username}」分配 ${formatCredits(amount)} 积分（约 ${formatTokens(tokens)} tokens）？`
        : `从「${target.username}」扣回 ${formatCredits(amount)} 积分（约 ${formatTokens(tokens)} tokens）？余额会被扣到 0 为止，不会变成负数。`,
      grantForm.mode === 'add' ? '分配积分' : '扣回积分',
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  saving.value = true
  try {
    const updated = await grantCredits(target.id, signed, grantForm.note.trim())
    grantVisible.value = false
    ElMessage.success(
      grantForm.mode === 'add'
        ? `已给 ${updated.username} 分配 ${formatCredits(amount)} 积分，当前余额 ${formatCredits(updated.credits)}`
        : `已从 ${updated.username} 扣回积分，当前余额 ${formatCredits(updated.credits)}`,
    )
    await load()
    if (isSelf(target)) await authStore.refreshCredits()
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    saving.value = false
  }
}

/* ---------------- 积分明细 ---------------- */
async function openLogs(user: AuthUser): Promise<void> {
  logsTarget.value = user
  logsVisible.value = true
  logsLoading.value = true
  logs.value = []
  try {
    logs.value = await getCreditLogs(user.id, 100)
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    logsLoading.value = false
  }
}

function logKindLabel(kind: CreditLogItem['kind']): string {
  if (kind === 'register') return '注册赠送'
  if (kind === 'deduct') return 'AI 消耗'
  return '管理员分配'
}

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

onMounted(() => {
  if (canManage.value) void load()
})
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>用户管理</h1>
          <p>
            仅超级管理员可管理账号与积分。1 积分 = {{ authStore.tokensPerCredit.toLocaleString('zh-CN') }}
            tokens（100 万 token = 100 积分），积分用完将无法使用 AI；模型可配置计费权重折算 tokens；
            超级管理员不限额度，用量照常记录。
          </p>
        </div>
        <div v-if="canManage" class="page-actions">
          <el-button :loading="loading" @click="load"><el-icon><Refresh /></el-icon>刷新</el-button>
          <el-button @click="openOrgManage">组织管理</el-button>
          <el-button :icon="Plus" @click="openOrgDialog">新建组织</el-button>
          <el-button type="primary" :icon="Plus" @click="openCreate">新建用户</el-button>
        </div>
      </header>

      <div v-if="!authStore.authEnabled" class="users-guard" role="status">
        <strong>当前未开启登录鉴权</strong>
        <span>单机模式下无需登录即可使用全部功能；如需管理账号与积分，请在后端启用 AUTH_ENABLED 后重启服务。</span>
      </div>
      <div v-else-if="!authStore.isSuperAdmin" class="users-guard warn" role="status">
        <strong>当前账号无权查看用户列表</strong>
        <span>用户与积分管理仅超级管理员可用，请联系超级管理员操作。</span>
      </div>

      <p v-if="errorText" class="users-error">{{ errorText }}</p>

      <el-table v-if="canManage" :data="items" class="users-table" row-key="id" size="default">
        <el-table-column label="用户名" min-width="140">
          <template #default="{ row }">
            <div class="user-cell">
              <RoleAvatar :name="row.username" :role="row.role" :size="28" />
              <span class="user-name">{{ row.username }}</span>
              <span v-if="isSelf(row)" class="user-self">当前账号</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="角色" width="140">
          <template #default="{ row }">
            <el-select
              :model-value="row.role"
              size="small"
              class="role-select"
              :disabled="isSelf(row)"
              @change="(value: AuthRole) => changeRole(row, value)"
            >
              <el-option
                v-for="option in ROLE_OPTIONS"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="可用积分" min-width="126">
          <template #default="{ row }">
            <div v-if="row.credits_exempt || row.role === 'super_admin'" class="credit-cell exempt">
              <span class="credit-main">不限</span>
              <span class="credit-sub">用量照常记录 · 已用 {{ formatCredits(row.total_used_credits) }} 积分</span>
            </div>
            <div v-else class="credit-cell" :class="{ empty: Number(row.credits ?? 0) <= 0 }">
              <span class="credit-main">{{ formatCredits(row.credits) }}</span>
              <span class="credit-sub">≈ {{ formatTokens(row.credit_tokens) }} tokens</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="所属组织" min-width="138">
          <template #default="{ row }">
            <el-select
              :model-value="row.org_id || 'default'"
              size="small"
              class="role-select"
              @change="(value: string) => changeOrg(row, value)"
            >
              <el-option
                v-for="org in orgs"
                :key="org.id"
                :label="org.name"
                :value="org.id"
              />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="二次验证" width="86">
          <template #default="{ row }">
            <el-tag v-if="row.mfa_enabled" size="small" type="success" effect="light">已开启</el-tag>
            <el-tag v-else size="small" type="info" effect="plain">未开启</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <span class="state-dot" :class="row.status === 'active' ? 'on' : 'off'">
              {{ row.status === 'active' ? '正常' : '已禁用' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="138">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="最近登录" width="138">
          <template #default="{ row }">{{ fmtTime(row.last_login_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="246" align="right" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.role !== 'super_admin' && !row.credits_exempt"
              link
              type="success"
              @click="openGrant(row)"
            >
              分配积分
            </el-button>
            <el-button link type="primary" @click="openLogs(row)">积分明细</el-button>
            <el-button link type="primary" @click="openPassword(row)">重置密码</el-button>
            <el-button
              v-if="row.mfa_enabled"
              link
              type="warning"
              @click="resetMfa(row)"
            >
              重置二次验证
            </el-button>
            <el-button
              link
              :type="row.status === 'active' ? 'warning' : 'success'"
              :disabled="isSelf(row)"
              @click="toggleStatus(row)"
            >
              {{ row.status === 'active' ? '禁用' : '启用' }}
            </el-button>
            <el-button link type="danger" :disabled="isSelf(row)" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <p v-if="canManage" class="users-tip">
        共 {{ items.length }} 个账号 · 超级管理员 {{ superAdminCount }} 个 · 管理员 {{ adminCount }} 个 ·
        普通用户 {{ userCount }} 个 · 组织 {{ orgs.length }} 个
      </p>
    </div>

    <!-- 组织管理 -->
    <el-dialog v-model="orgManageVisible" title="组织管理" width="520px" append-to-body>
      <div class="org-manage-list">
        <div v-for="org in orgs" :key="org.id" class="org-manage-row">
          <div class="org-manage-main">
            <strong>{{ org.name }}</strong>
            <span>{{ org.user_count }} 个成员{{ org.id === 'default' ? ' · 默认组织' : '' }}</span>
          </div>
          <div class="org-manage-actions">
            <el-button
              link
              type="primary"
              :disabled="org.id === 'default'"
              @click="renameOrgItem(org)"
            >
              重命名
            </el-button>
            <el-button
              link
              type="danger"
              :disabled="org.id === 'default' || org.user_count > 0"
              @click="removeOrgItem(org)"
            >
              删除
            </el-button>
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="orgManageVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 新建组织 -->
    <el-dialog v-model="orgVisible" title="新建组织" width="400px" append-to-body>
      <el-form label-position="top" @submit.prevent="submitOrg">
        <el-form-item label="组织名称">
          <el-input v-model="orgName" maxlength="32" placeholder="2~32 个字符，例如：杭州投放一组" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="orgVisible = false">取消</el-button>
        <el-button type="primary" :loading="orgSaving" @click="submitOrg">创建</el-button>
      </template>
    </el-dialog>

    <!-- 新建用户 -->
    <el-dialog v-model="createVisible" title="新建用户" width="440px" append-to-body>
      <el-form label-position="top">
        <el-form-item label="用户名">
          <el-input v-model="createForm.username" maxlength="64" placeholder="2~64 个字符，登录用" />
        </el-form-item>
        <el-form-item label="初始密码">
          <div class="password-row">
            <el-input
              v-model="createForm.password"
              type="password"
              show-password
              maxlength="64"
              placeholder="6~64 位，交付后请提醒对方修改"
            />
            <el-button @click="regeneratePassword">重新生成</el-button>
          </div>
        </el-form-item>
        <el-form-item label="所属组织（普通管理员只能查看本组织成员的会话与任务）">
          <el-select v-model="createForm.orgId" class="full-width">
            <el-option v-for="org in orgs" :key="org.id" :label="org.name" :value="org.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="角色">
          <el-radio-group v-model="createForm.role">
            <el-radio-button v-for="option in ROLE_OPTIONS" :key="option.value" :value="option.value">
              {{ option.label }}
            </el-radio-button>
          </el-radio-group>
          <p class="dialog-hint form-hint">
            {{ ROLE_OPTIONS.find((item) => item.value === createForm.role)?.desc }}
          </p>
        </el-form-item>
        <el-form-item label="初始积分（可选）">
          <el-input-number
            v-model="createForm.initialCredits"
            :min="0"
            :max="1000000"
            :step="10"
            controls-position="right"
            class="credits-input"
          />
          <p class="dialog-hint form-hint">
            ≈ {{ formatTokens(createForm.initialCredits * authStore.tokensPerCredit) }} tokens，创建后仍可随时调整
          </p>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 分配积分 -->
    <el-dialog v-model="grantVisible" title="分配积分" width="460px" append-to-body>
      <div v-if="grantTarget" class="grant-summary">
        <RoleAvatar :name="grantTarget.username" :role="grantTarget.role" :size="26" />
        <span class="grant-user">{{ grantTarget.username }}</span>
        <span class="grant-balance">
          当前余额
          <strong>
            {{ grantTarget.role === 'super_admin' ? '不限' : `${formatCredits(grantTarget.credits)} 积分` }}
          </strong>
        </span>
      </div>
      <el-form label-position="top">
        <el-form-item label="操作类型">
          <el-radio-group v-model="grantForm.mode">
            <el-radio-button value="add">分配积分</el-radio-button>
            <el-radio-button value="deduct">扣回积分</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="积分数量">
          <el-input-number
            v-model="grantForm.amount"
            :min="0.0001"
            :max="1000000"
            :step="10"
            :precision="2"
            controls-position="right"
            class="credits-input"
          />
          <div class="quick-row">
            <button
              v-for="value in QUICK_CREDITS"
              :key="value"
              type="button"
              class="quick-chip"
              :class="{ active: Number(grantForm.amount) === value }"
              @click="pickQuick(value)"
            >
              {{ grantForm.mode === 'add' ? '+' : '-' }}{{ value }}
            </button>
          </div>
          <p class="dialog-hint form-hint">
            对应约
            <strong>{{ formatTokens(Math.max(0, Number(grantForm.amount || 0)) * authStore.tokensPerCredit) }} tokens</strong>
            （1 积分 = {{ authStore.tokensPerCredit.toLocaleString('zh-CN') }} tokens）
          </p>
        </el-form-item>
        <el-form-item label="备注（可选）">
          <el-input
            v-model="grantForm.note"
            maxlength="200"
            show-word-limit
            placeholder="例如：12 月额度 / 项目充值"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="grantVisible = false">取消</el-button>
        <el-button
          :type="grantForm.mode === 'add' ? 'primary' : 'warning'"
          :loading="saving"
          @click="submitGrant"
        >
          {{ grantForm.mode === 'add' ? '确认分配' : '确认扣回' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 积分明细 -->
    <el-dialog v-model="logsVisible" title="积分明细" width="640px" append-to-body>
      <div v-if="logsTarget" class="grant-summary">
        <RoleAvatar :name="logsTarget.username" :role="logsTarget.role" :size="26" />
        <span class="grant-user">{{ logsTarget.username }}</span>
        <span class="grant-balance">
          当前余额
          <strong>
            {{ logsTarget.role === 'super_admin' ? '不限' : `${formatCredits(logsTarget.credits)} 积分` }}
          </strong>
        </span>
      </div>
      <el-table :data="logs" v-loading="logsLoading" size="small" max-height="360" empty-text="暂无积分流水">
        <el-table-column label="时间" width="150">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="类型" width="96">
          <template #default="{ row }">
            <span class="log-kind" :class="row.kind">{{ logKindLabel(row.kind) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="变动" width="120">
          <template #default="{ row }">
            <span class="log-delta" :class="row.delta_credits >= 0 ? 'plus' : 'minus'">
              {{ row.delta_credits >= 0 ? '+' : '' }}{{ formatCredits(row.delta_credits) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="余额" width="90">
          <template #default="{ row }">{{ formatCredits(row.balance_after_credits) }}</template>
        </el-table-column>
        <el-table-column label="备注 / 用量明细" min-width="220">
          <template #default="{ row }">
            <div class="log-note">{{ row.note || '—' }}</div>
            <div v-if="row.kind === 'deduct' && (row.model || row.prompt_tokens || row.completion_tokens)" class="log-operator">
              <span v-if="row.model">模型：{{ row.model === '未记录模型' ? row.model : row.model }}</span>
              <span v-if="row.prompt_tokens || row.completion_tokens">
                输入 {{ row.prompt_tokens || 0 }} / 输出 {{ row.completion_tokens || 0 }} tokens
              </span>
              <span v-if="row.weight && row.weight !== 1">权重 {{ row.weight }}×</span>
            </div>
            <div v-if="row.operator_name" class="log-operator">操作人：{{ row.operator_name }}</div>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 重置密码 -->
    <el-dialog v-model="passwordVisible" title="重置密码" width="400px" append-to-body>
      <p class="dialog-hint">
        为「{{ passwordTarget?.username }}」设置新密码，保存后{{
          passwordTarget && isSelf(passwordTarget)
            ? '当前登录会立即退出，需要用新密码重新登录'
            : '该账号的旧登录令牌立即失效'
        }}。
      </p>
      <el-input
        v-model="newPassword"
        type="password"
        show-password
        maxlength="64"
        :placeholder="passwordPolicyHint({ minLength: authStore.passwordMinLength, requireComplexity: authStore.passwordRequireComplexity })"
      />
      <template #footer>
        <el-button @click="passwordVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitPassword">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.org-manage-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.org-manage-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 10px;
  background: var(--panel, #fff);
}
.org-manage-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.org-manage-main strong {
  font-size: 13px;
}
.org-manage-main span {
  font-size: 11px;
  color: var(--muted, #6b7280);
}
.org-manage-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
.users-error {
  margin: 0 0 10px;
  font-size: 12px;
  color: #c2410c;
}

.users-guard {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0 0 14px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.users-guard strong {
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.users-guard.warn {
  border-color: rgba(245, 158, 11, 0.35);
  background: rgba(245, 158, 11, 0.08);
}

.users-table {
  width: 100%;
  max-width: 100%;
  border-radius: 12px;
  overflow: hidden;
}

.users-table :deep(.el-button.is-link) {
  padding: 4px 0;
  font-size: 13px;
}

.users-table :deep(.el-button + .el-button) {
  margin-left: 9px;
}

.users-table :deep(.cell) {
  white-space: nowrap;
}

.user-cell {
  display: flex;
  align-items: center;
  gap: 10px;
}

.user-name {
  font-weight: 550;
}

.user-self {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}

.role-select {
  width: 112px;
}

.credit-cell {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.credit-main {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--el-color-primary);
}

.credit-sub {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.credit-cell.empty .credit-main {
  color: var(--el-color-danger);
}

.credit-cell.exempt .credit-main {
  color: #d97706;
}

.state-dot {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.state-dot::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #94a3b8;
}

.state-dot.on::before {
  background: #22c55e;
}

.state-dot.off {
  color: var(--el-text-color-secondary);
}

.state-dot.off::before {
  background: #cbd5e1;
}

.users-tip {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.dialog-hint {
  margin: 0 0 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.form-hint {
  margin: 6px 0 0;
  width: 100%;
}

.password-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

.credits-input {
  width: 180px;
}

.grant-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
}

.grant-user {
  font-weight: 600;
}

.grant-balance {
  margin-left: auto;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.grant-balance strong {
  color: var(--el-color-primary);
  font-size: 13px;
}

.quick-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  width: 100%;
}

.quick-chip {
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--el-border-color);
  background: transparent;
  font-size: 12px;
  color: var(--el-text-color-regular);
  cursor: pointer;
  transition: all 0.16s ease;
}

.quick-chip:hover,
.quick-chip.active {
  border-color: var(--el-color-primary);
  color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.log-kind {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 6px;
  font-size: 11px;
  background: var(--el-fill-color);
  color: var(--el-text-color-regular);
}

.log-kind.grant {
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}

.log-kind.register {
  background: var(--el-color-success-light-9);
  color: var(--el-color-success);
}

.log-kind.deduct {
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning);
}

.log-delta {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.log-delta.plus {
  color: var(--el-color-success);
}

.log-delta.minus {
  color: var(--el-color-danger);
}

.log-note {
  font-size: 12px;
  line-height: 1.5;
}

.log-operator {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

@media (max-width: 768px) {
  .password-row {
    flex-wrap: wrap;
  }

  .password-row .el-input {
    flex: 1 1 100%;
  }
}
</style>