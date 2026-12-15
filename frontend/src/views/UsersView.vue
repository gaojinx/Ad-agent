<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { createUser, deleteUser, listUsers, updateUser } from '@/api/auth'
import { ApiError } from '@/api/http'
import type { AuthRole, AuthUser } from '@/api/types'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import { useAuthStore } from '@/stores/auth'

const authStore = useAuthStore()

const items = ref<AuthUser[]>([])
const loading = ref(false)
const saving = ref(false)
const errorText = ref('')

const createVisible = ref(false)
const createForm = reactive({ username: '', password: '', role: 'user' as AuthRole })

const passwordVisible = ref(false)
const passwordTarget = ref<AuthUser | null>(null)
const newPassword = ref('')

const isSelf = (user: AuthUser): boolean => user.id === authStore.user?.id
const adminCount = computed(() => items.value.filter((item) => item.role === 'admin' && item.status === 'active').length)

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return error instanceof Error ? error.message : '操作失败'
}

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    items.value = await listUsers()
  } catch (error) {
    errorText.value = messageOf(error)
  } finally {
    loading.value = false
  }
}

function openCreate(): void {
  createForm.username = ''
  createForm.password = ''
  createForm.role = 'user'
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
    ElMessage.warning('初始密码至少 6 位')
    return
  }
  saving.value = true
  try {
    await createUser({ username, password: createForm.password, role: createForm.role })
    createVisible.value = false
    ElMessage.success(`已创建用户 ${username}`)
    await load()
  } catch (error) {
    ElMessage.error(messageOf(error))
  } finally {
    saving.value = false
  }
}

async function toggleRole(user: AuthUser): Promise<void> {
  if (isSelf(user)) {
    ElMessage.warning('当前登录账号的角色不可自行修改')
    return
  }
  const nextRole: AuthRole = user.role === 'admin' ? 'user' : 'admin'
  if (user.role === 'admin' && adminCount.value <= 1) {
    ElMessage.warning('至少保留一个启用状态的管理员')
    return
  }
  try {
    await ElMessageBox.confirm(
      nextRole === 'admin'
        ? `将「${user.username}」提升为管理员？管理员可管理所有用户与系统配置。`
        : `将「${user.username}」降为普通用户？该账号将无法进入设置页。`,
      '修改角色',
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await updateUser(user.id, { role: nextRole })
    ElMessage.success('角色已更新')
    await load()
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
  if (nextStatus === 'disabled' && user.role === 'admin' && adminCount.value <= 1) {
    ElMessage.warning('至少保留一个启用状态的管理员')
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
  if (newPassword.value.length < 6) {
    ElMessage.warning('新密码至少 6 位')
    return
  }
  saving.value = true
  try {
    await updateUser(target.id, { password: newPassword.value })
    passwordVisible.value = false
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

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

onMounted(load)
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>用户管理</h1>
          <p>账号由管理员统一分配；普通用户只能访问自己的会话与长期记忆，设置类页面仅管理员可见。</p>
        </div>
        <div class="page-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button type="primary" :icon="Plus" @click="openCreate">新建用户</el-button>
        </div>
      </header>

      <p v-if="errorText" class="users-error">{{ errorText }}</p>

      <el-table :data="items" class="users-table" row-key="id" size="default">
        <el-table-column label="用户名" min-width="180">
          <template #default="{ row }">
            <div class="user-cell">
              <RoleAvatar :name="row.username" :role="row.role" :size="28" />
              <span class="user-name">{{ row.username }}</span>
              <span v-if="isSelf(row)" class="user-self">当前账号</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="角色" width="130">
          <template #default="{ row }">
            <el-button
              link
              :type="row.role === 'admin' ? 'primary' : 'info'"
              :disabled="isSelf(row)"
              @click="toggleRole(row)"
            >
              {{ row.role === 'admin' ? '管理员' : '普通用户' }}
            </el-button>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="120">
          <template #default="{ row }">
            <span class="state-dot" :class="row.status === 'active' ? 'on' : 'off'">
              {{ row.status === 'active' ? '正常' : '已禁用' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="最近登录" width="170">
          <template #default="{ row }">{{ fmtTime(row.last_login_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" min-width="220" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openPassword(row)">重置密码</el-button>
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

      <p class="users-tip">
        共 {{ items.length }} 个账号，其中启用状态的管理员 {{ adminCount }} 个。
      </p>
    </div>

    <el-dialog v-model="createVisible" title="新建用户" width="420px" append-to-body>
      <el-form label-position="top">
        <el-form-item label="用户名">
          <el-input v-model="createForm.username" maxlength="64" placeholder="2~64 个字符，登录用" />
        </el-form-item>
        <el-form-item label="初始密码">
          <el-input
            v-model="createForm.password"
            type="password"
            show-password
            maxlength="64"
            placeholder="6~64 位，数字或字母均可，交付后请提醒对方修改"
          />
        </el-form-item>
        <el-form-item label="角色">
          <el-radio-group v-model="createForm.role">
            <el-radio-button value="user">普通用户</el-radio-button>
            <el-radio-button value="admin">管理员</el-radio-button>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="passwordVisible" title="重置密码" width="400px" append-to-body>
      <p class="dialog-hint">为「{{ passwordTarget?.username }}」设置新密码，保存后该账号的旧登录令牌立即失效。</p>
      <el-input
        v-model="newPassword"
        type="password"
        show-password
        maxlength="64"
        placeholder="至少 6 位，纯数字也可以"
      />
      <template #footer>
        <el-button @click="passwordVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitPassword">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.users-error {
  margin: 0 0 10px;
  font-size: 12px;
  color: #c2410c;
}

.users-table {
  border-radius: 12px;
  overflow: hidden;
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
</style>
