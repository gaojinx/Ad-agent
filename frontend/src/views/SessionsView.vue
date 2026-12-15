<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh, Search } from '@element-plus/icons-vue'

import { getSessionTurns, getSessions } from '@/api/chat'
import { ApiError } from '@/api/http'
import type { SessionSummary, SessionTurn } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import RoleAvatar from '@/components/common/RoleAvatar.vue'

const PAGE_SIZE = 20
const page = ref(1)

const items = ref<SessionSummary[]>([])
const loading = ref(false)
const errorText = ref('')
const keyword = ref('')
const ownerFilter = ref('')

const drawerVisible = ref(false)
const drawerLoading = ref(false)
const drawerError = ref('')
const detailTitle = ref('')
const detailOwner = ref('')
const turns = ref<SessionTurn[]>([])

const owners = computed(() => {
  const names = new Set<string>()
  for (const item of items.value) {
    if (item.owner_name) names.add(item.owner_name)
  }
  return [...names].sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'))
})

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return items.value.filter((item) => {
    if (ownerFilter.value && item.owner_name !== ownerFilter.value) return false
    if (!kw) return true
    return (
      item.title.toLowerCase().includes(kw) ||
      (item.owner_name ?? '').toLowerCase().includes(kw)
    )
  })
})

const userCount = computed(() => new Set(items.value.map((item) => item.owner_id || '')).size)

const paged = computed(() => {
  const start = (page.value - 1) * PAGE_SIZE
  return filtered.value.slice(start, start + PAGE_SIZE)
})

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return error instanceof Error ? error.message : '操作失败'
}

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    const result = await getSessions(200, 'all')
    items.value = result.items
  } catch (error) {
    errorText.value = messageOf(error)
  } finally {
    loading.value = false
  }
}

async function openTurns(row: SessionSummary): Promise<void> {
  detailTitle.value = row.title || '未命名会话'
  detailOwner.value = row.owner_name || '未知账号'
  turns.value = []
  drawerError.value = ''
  drawerVisible.value = true
  drawerLoading.value = true
  try {
    const result = await getSessionTurns(row.session_id, 100, 'all')
    turns.value = result.turns
  } catch (error) {
    drawerError.value = messageOf(error)
  } finally {
    drawerLoading.value = false
  }
}

function onFilterChange(): void {
  page.value = 1
}

onMounted(load)
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>全部会话</h1>
          <p>
            管理员可查看所有账号的对话记录，普通用户只看到自己的会话；这里只读，不提供代改他人对话的操作。
          </p>
        </div>
        <div class="page-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        </div>
      </header>

      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索标题或账号"
          class="list-search"
          @input="onFilterChange"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select
          v-model="ownerFilter"
          class="list-filter"
          placeholder="全部账号"
          clearable
          @change="onFilterChange"
        >
          <el-option label="全部账号" value="" />
          <el-option v-for="name in owners" :key="name" :label="name" :value="name" />
        </el-select>
      </div>

      <p v-if="errorText" class="sessions-error">{{ errorText }}</p>

      <el-table :data="paged" class="sessions-table" row-key="session_id" size="default">
        <el-table-column label="账号" width="170">
          <template #default="{ row }">
            <div class="owner-cell">
              <RoleAvatar
                :name="row.owner_name || '未知账号'"
                :role="row.owner_role === 'admin' ? 'admin' : 'user'"
                :size="26"
              />
              <span>{{ row.owner_name || '未知账号' }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="会话标题" min-width="320">
          <template #default="{ row }">
            <span class="session-title" :title="row.title">{{ row.title || '未命名会话' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="轮次" width="90">
          <template #default="{ row }">{{ row.turn_count }}</template>
        </el-table-column>
        <el-table-column label="最近更新" width="170">
          <template #default="{ row }">{{ fmtTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="120" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openTurns(row)">查看对话</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="sessions-foot">
        <span class="sessions-tip">
          共 {{ filtered.length }} 个会话，来自 {{ userCount }} 个账号。
        </span>
        <el-pagination
          v-model:current-page="page"
          :page-size="PAGE_SIZE"
          :total="filtered.length"
          layout="prev, pager, next"
          background
          small
          hide-on-single-page
        />
      </div>
    </div>

    <el-drawer v-model="drawerVisible" size="560px" append-to-body destroy-on-close>
      <template #header>
        <div class="drawer-head">
          <p class="drawer-title">{{ detailTitle }}</p>
          <p class="drawer-sub">{{ detailOwner }}</p>
        </div>
      </template>
      <div v-loading="drawerLoading" class="turn-list">
        <p v-if="drawerError" class="sessions-error">{{ drawerError }}</p>
        <div v-for="turn in turns" :key="turn.seq" class="turn-item">
          <p class="turn-q">{{ turn.question || '（空问题）' }}</p>
          <p class="turn-time">{{ fmtTime(turn.created_at) }}</p>
          <ReportMarkdown v-if="turn.answer" class="turn-a" :markdown="turn.answer" />
          <p v-else class="turn-a">（无回答记录）</p>
        </div>
        <p v-if="!drawerLoading && !turns.length" class="turn-empty">这个会话没有留下轮次记录。</p>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.sessions-error {
  margin: 0 0 10px;
  font-size: 12px;
  color: #c2410c;
}

.sessions-table {
  border-radius: 12px;
  overflow: hidden;
}

.owner-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.session-title {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}

.sessions-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
}

.sessions-tip {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.drawer-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.drawer-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.drawer-sub {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.turn-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 120px;
}

.turn-item {
  padding: 12px 14px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
}

.turn-q {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
}

.turn-time {
  margin: 0 0 8px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.turn-a {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--el-text-color-regular);
  word-break: break-word;
}

.turn-a :deep(p) {
  margin: 0 0 6px;
}

.turn-a :deep(p:last-child) {
  margin-bottom: 0;
}

.turn-a :deep(ul),
.turn-a :deep(ol) {
  margin: 4px 0 6px;
  padding-left: 18px;
}

.turn-empty {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>