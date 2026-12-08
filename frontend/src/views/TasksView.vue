<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { Clock, Refresh } from '@element-plus/icons-vue'

import type { ScheduledTask, ScheduledTaskPayload } from '@/api/types'
import { useTasksStore } from '@/stores/tasks'

const store = useTasksStore()

const reportVisible = ref(false)
const reportTitle = ref('')
const reportText = ref('')

const draft = reactive<ScheduledTaskPayload>({
  name: '每日投放日报',
  question: '生成昨日投放日报',
  frequency: 'daily',
  time: '09:00',
  enabled: true,
})

function resetDraft(): void {
  draft.name = '每日投放日报'
  draft.question = '生成昨日投放日报'
  draft.frequency = 'daily'
  draft.time = '09:00'
  draft.enabled = true
}

async function addTask(): Promise<void> {
  if (await store.create({ ...draft })) resetDraft()
}

async function runTaskNow(task: ScheduledTask): Promise<void> {
  const result = await store.run(task)
  if (result.ok) {
    reportTitle.value = result.name
    reportText.value = result.report
    reportVisible.value = true
  }
}

function formatTime(value: string): string {
  if (!value) return '-'
  return value.replace('T', ' ').slice(0, 16)
}

onMounted(() => {
  void store.load()
})
</script>

<template>
  <div class="tasks-view" v-loading="store.loading">
    <div class="tasks-inner">
      <header class="tasks-head">
        <div>
          <h1>定时任务</h1>
          <p>按天或工作日自动执行投放问题并生成日报，共 {{ store.activeCount }} 个启用中。</p>
        </div>
        <el-button :icon="Refresh" :loading="store.loading" @click="store.load()">刷新</el-button>
      </header>

      <section class="settings-card task-create-card page">
        <div class="settings-card-head">
          <h2>新增任务</h2>
          <span class="muted">保存后按计划自动执行</span>
        </div>
        <el-input v-model="draft.name" placeholder="任务名称" class="task-name" />
        <el-input v-model="draft.question" placeholder="执行的问题，如：生成昨日投放日报" />
        <div class="task-create-row">
          <el-select v-model="draft.frequency" class="task-frequency">
            <el-option label="每天" value="daily" />
            <el-option label="工作日" value="weekdays" />
          </el-select>
          <el-input v-model="draft.time" class="task-time" placeholder="09:00">
            <template #prefix><el-icon :size="13"><Clock /></el-icon></template>
          </el-input>
          <el-switch v-model="draft.enabled" active-text="启用" />
          <el-button type="primary" :loading="store.saving" @click="addTask">新增任务</el-button>
        </div>
      </section>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>任务列表</h2>
          <span class="muted">{{ store.tasks.length ? `${store.tasks.length} 个任务` : '暂无任务' }}</span>
        </div>

        <ul v-if="store.tasks.length" class="task-list">
          <li v-for="task in store.tasks" :key="task.id" class="task-item">
            <div class="task-item-head">
              <el-input v-model="task.name" class="task-name" />
              <el-switch
                :model-value="task.enabled"
                inline-prompt
                active-text="启"
                inactive-text="停"
                @change="store.toggle(task)"
              />
              <el-button text type="primary" :loading="store.runningId === task.id" @click="runTaskNow(task)">
                立即执行
              </el-button>
              <el-button text @click="store.update(task)">保存</el-button>
              <el-button text type="danger" @click="store.remove(task)">删除</el-button>
            </div>
            <div class="task-item-body">
              <el-input v-model="task.question" placeholder="执行的问题" />
              <div class="task-item-body-row">
                <el-select v-model="task.frequency" class="task-frequency">
                  <el-option label="每天" value="daily" />
                  <el-option label="工作日" value="weekdays" />
                </el-select>
                <el-input v-model="task.time" class="task-time">
                  <template #prefix><el-icon :size="13"><Clock /></el-icon></template>
                </el-input>
              </div>
            </div>
            <div class="task-item-meta">
              <span>下次：{{ formatTime(task.next_run_at) }}</span>
              <span>上次：{{ formatTime(task.last_run_at) }}</span>
              <span v-if="task.last_status" :class="['task-status', task.last_status]">
                {{ task.last_status === 'success' ? '成功' : task.last_status === 'failed' ? '失败' : task.last_status }}
              </span>
              <el-link
                v-if="task.last_report"
                type="primary"
                :underline="false"
                @click="reportTitle = task.name; reportText = task.last_report; reportVisible = true"
              >
                查看报告
              </el-link>
            </div>
            <p v-if="task.last_error" class="task-error">{{ task.last_error }}</p>
          </li>
        </ul>
        <p v-else class="task-empty">暂无定时任务，可在上方创建。</p>
      </section>
    </div>

    <el-dialog v-model="reportVisible" :title="reportTitle" width="680px">
      <pre class="report-pre">{{ reportText }}</pre>
    </el-dialog>
  </div>
</template>
