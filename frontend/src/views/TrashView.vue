<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Delete, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import type { TrashedSkill, TrashedTask } from '@/api/types'
import { TRASH_RETENTION_DAYS, useChatStore } from '@/stores/chat'
import type { TrashedConversation } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import { useTasksStore } from '@/stores/tasks'

const chatStore = useChatStore()
const tasksStore = useTasksStore()
const skillsStore = useSkillsStore()
const activeType = ref<'conversation' | 'task' | 'skill'>('conversation')
const keyword = ref('')

const trashTotal = computed(
  () => chatStore.trashCount + tasksStore.trashCount + skillsStore.trashCount,
)

const filteredConversations = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return chatStore.trash
  return chatStore.trash.filter(
    (item) =>
      item.title.toLowerCase().includes(kw) ||
      item.messages.some((message) => message.text.toLowerCase().includes(kw)),
  )
})

const filteredTasks = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return tasksStore.trash
  return tasksStore.trash.filter(
    (item) => item.name.toLowerCase().includes(kw) || item.question.toLowerCase().includes(kw),
  )
})

const filteredSkills = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return skillsStore.trash
  return skillsStore.trash.filter(
    (item) =>
      item.title.toLowerCase().includes(kw) ||
      item.name.toLowerCase().includes(kw) ||
      item.keywords.some((word) => word.toLowerCase().includes(kw)),
  )
})

onMounted(() => {
  // 进入页面时再清理一次，覆盖长时间不刷新导致已过期的情况
  chatStore.purgeExpiredTrash()
  void tasksStore.loadTrash()
  void skillsStore.loadTrash()
})

function remainingDays(deletedAt: number): number {
  const expireAt = deletedAt + TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000
  return Math.max(0, Math.ceil((expireAt - Date.now()) / (24 * 60 * 60 * 1000)))
}

function stringRemainingDays(deletedAt: string): number {
  return remainingDays(new Date(deletedAt).getTime())
}

function taskRemainingDays(item: TrashedTask): number {
  return stringRemainingDays(item.deleted_at)
}

function skillRemainingDays(item: TrashedSkill): number {
  return stringRemainingDays(item.deleted_at)
}

function formatTime(ts: number | string): string {
  if (!ts) return '-'
  const date = typeof ts === 'number' ? new Date(ts) : new Date(ts)
  if (Number.isNaN(date.getTime())) return '-'
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function preview(item: TrashedConversation): string {
  const lastUser = [...item.messages].reverse().find((message) => message.role === 'user')
  const text = lastUser?.text?.trim()
  return text ? text.replace(/\s+/g, ' ') : '（该对话没有文本内容）'
}

function frequencyLabel(frequency: TrashedTask['frequency']): string {
  return frequency === 'weekdays' ? '工作日' : '每天'
}

function restoreConversation(item: TrashedConversation): void {
  if (chatStore.restoreConversation(item.id)) {
    ElMessage.success(`已恢复「${item.title}」，可在对话列表继续查看`)
  }
}

async function purgeConversation(item: TrashedConversation): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `彻底删除对话「${item.title}」？删除后不可恢复。`,
      '彻底删除',
      { type: 'warning', confirmButtonText: '彻底删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  if (chatStore.purgeConversation(item.id)) ElMessage.success('已彻底删除')
}

async function emptyConversations(): Promise<void> {
  if (!chatStore.trashCount) return
  try {
    await ElMessageBox.confirm(
      `清空回收站中的 ${chatStore.trashCount} 个对话？清空后不可恢复。`,
      '清空回收站',
      { type: 'warning', confirmButtonText: '清空', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const count = chatStore.emptyTrash()
  ElMessage.success(`已清空 ${count} 个对话`)
}

function emptyCurrentTrash(): void {
  if (activeType.value === 'task') void tasksStore.emptyTrash()
  else if (activeType.value === 'skill') void skillsStore.emptyTrash()
  else void emptyConversations()
}
</script>

<template>
  <div
    class="settings-view"
    v-loading="
      (activeType === 'task' && tasksStore.trashLoading) ||
      (activeType === 'skill' && skillsStore.trashLoading)
    "
  >
    <div class="settings-inner wide">
      <header class="settings-head">
        <div>
          <h1>回收站</h1>
          <p>
            删除的对话、定时任务与技能保留 {{ TRASH_RETENTION_DAYS }} 天，到期自动清理；期间可恢复或彻底删除。
          </p>
        </div>
        <el-button type="danger" plain :icon="Delete" :disabled="!trashTotal" @click="emptyCurrentTrash">
          清空所在分类
        </el-button>
      </header>

      <div class="list-toolbar">
        <el-radio-group v-model="activeType" class="trash-switch">
          <el-radio-button value="conversation">
            对话 {{ chatStore.trashCount }}
          </el-radio-button>
          <el-radio-button value="task">
            定时任务 {{ tasksStore.trashCount }}
          </el-radio-button>
          <el-radio-button value="skill">
            技能 {{ skillsStore.trashCount }}
          </el-radio-button>
        </el-radio-group>
        <el-input v-model="keyword" clearable placeholder="搜索回收站内容" class="list-search">
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
      </div>

      <div v-if="activeType === 'conversation'" class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head trash-head">
            <span>对话</span>
            <span>消息数</span>
            <span>剩余天数</span>
            <span>删除时间</span>
            <span>操作</span>
          </div>

          <div v-for="item in filteredConversations" :key="item.id" class="list-row trash-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="item.title">{{ item.title }}</div>
              <p class="trash-snippet" :title="preview(item)">{{ preview(item) }}</p>
            </div>

            <div class="list-cell list-cell-strong">{{ item.messages.length }}</div>

            <div class="list-cell list-cell-strong">{{ remainingDays(item.deletedAt) }} 天</div>

            <div class="list-cell list-cell-sub">{{ formatTime(item.deletedAt) }}</div>

            <div class="list-cell list-actions">
              <button class="row-action pill" type="button" @click="restoreConversation(item)">
                恢复
              </button>
              <button class="row-action pill danger" type="button" @click="purgeConversation(item)">
                彻底删除
              </button>
            </div>
          </div>

          <p v-if="!filteredConversations.length" class="list-empty">
            {{ chatStore.trashCount ? '没有匹配的对话' : '回收站里没有对话，删除的对话会暂存在这里' }}
          </p>
        </div>
      </div>

      <div v-else-if="activeType === 'task'" class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head task-trash-head">
            <span>任务</span>
            <span>频率</span>
            <span>剩余天数</span>
            <span>删除时间</span>
            <span>操作</span>
          </div>

          <div v-for="item in filteredTasks" :key="item.id" class="list-row task-trash-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="item.name">{{ item.name }}</div>
              <p class="trash-snippet" :title="item.question">{{ item.question }}</p>
            </div>

            <div class="list-cell">
              <div class="list-cell-strong">{{ frequencyLabel(item.frequency) }}</div>
              <div class="list-cell-sub">{{ item.time }}</div>
            </div>

            <div class="list-cell list-cell-strong">{{ taskRemainingDays(item) }} 天</div>

            <div class="list-cell list-cell-sub">{{ formatTime(item.deleted_at) }}</div>

            <div class="list-cell list-actions">
              <button class="row-action pill" type="button" @click="tasksStore.restoreFromTrash(item)">
                恢复
              </button>
              <button
                class="row-action pill danger"
                type="button"
                @click="tasksStore.purgeFromTrash(item)"
              >
                彻底删除
              </button>
            </div>
          </div>

          <p v-if="!filteredTasks.length" class="list-empty">
            {{ tasksStore.trashCount ? '没有匹配的任务' : '回收站里没有任务，删除的定时任务会暂存在这里' }}
          </p>
        </div>
      </div>

      <div v-else class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head skill-trash-head">
            <span>技能</span>
            <span>关键词</span>
            <span>剩余天数</span>
            <span>删除时间</span>
            <span>操作</span>
          </div>

          <div v-for="item in filteredSkills" :key="item.name" class="list-row skill-trash-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="item.title">{{ item.title }}</div>
              <div class="list-cell-sub">{{ item.name }} · {{ item.source }}</div>
            </div>

            <div class="list-cell skill-keywords">
              <el-tag v-for="word in item.keywords" :key="word" size="small" effect="plain" round>
                {{ word }}
              </el-tag>
            </div>

            <div class="list-cell list-cell-strong">{{ skillRemainingDays(item) }} 天</div>

            <div class="list-cell list-cell-sub">{{ formatTime(item.deleted_at) }}</div>

            <div class="list-cell list-actions">
              <button
                class="row-action pill"
                type="button"
                @click="skillsStore.restoreFromTrash(item)"
              >
                恢复
              </button>
              <button
                class="row-action pill danger"
                type="button"
                @click="skillsStore.purgeFromTrash(item)"
              >
                彻底删除
              </button>
            </div>
          </div>

          <p v-if="!filteredSkills.length" class="list-empty">
            {{ skillsStore.trashCount ? '没有匹配的技能' : '回收站里没有技能，删除的技能会暂存在这里' }}
          </p>
        </div>
      </div>
    </div>
  </div>
</template>
