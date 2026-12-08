import { computed, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { defineStore } from 'pinia'

import { createTask, deleteTask, getTasks, runTask, updateTask } from '@/api'
import type { ScheduledTask, ScheduledTaskPayload } from '@/api/types'

/** 定时任务：侧栏与抽屉共用 */
export const useTasksStore = defineStore('tasks', () => {
  const tasks = ref<ScheduledTask[]>([])
  const loading = ref(false)
  const saving = ref(false)
  const runningId = ref('')
  const loaded = ref(false)

  const activeCount = computed(() => tasks.value.filter((item) => item.enabled).length)

  function validate(payload: ScheduledTaskPayload): string | null {
    if (!payload.name.trim()) return '任务名称不能为空'
    if (!payload.question.trim()) return '任务问题不能为空'
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(payload.time)) return '执行时间格式应为 HH:MM'
    return null
  }

  function payloadOf(task: ScheduledTask): ScheduledTaskPayload {
    return {
      name: task.name,
      question: task.question,
      frequency: task.frequency,
      time: task.time,
      enabled: task.enabled,
    }
  }

  function replace(task: ScheduledTask): void {
    const index = tasks.value.findIndex((item) => item.id === task.id)
    if (index >= 0) tasks.value[index] = task
  }

  async function load(): Promise<void> {
    loading.value = true
    try {
      tasks.value = (await getTasks()).items
      loaded.value = true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '定时任务加载失败')
    } finally {
      loading.value = false
    }
  }

  async function create(draft: ScheduledTaskPayload): Promise<boolean> {
    const message = validate(draft)
    if (message) {
      ElMessage.warning(message)
      return false
    }
    saving.value = true
    try {
      tasks.value = [await createTask({ ...draft }), ...tasks.value]
      ElMessage.success('定时任务已创建')
      return true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '创建任务失败')
      return false
    } finally {
      saving.value = false
    }
  }

  async function update(task: ScheduledTask): Promise<void> {
    const message = validate(payloadOf(task))
    if (message) {
      ElMessage.warning(message)
      return
    }
    try {
      replace(await updateTask(task.id, payloadOf(task)))
      ElMessage.success('任务已保存')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '保存任务失败')
    }
  }

  async function toggle(task: ScheduledTask): Promise<void> {
    try {
      replace(await updateTask(task.id, { ...payloadOf(task), enabled: !task.enabled }))
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '切换任务状态失败')
    }
  }

  async function remove(task: ScheduledTask): Promise<void> {
    try {
      await ElMessageBox.confirm(`确定删除定时任务「${task.name}」吗？`, '删除任务', {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      })
    } catch {
      return
    }
    try {
      await deleteTask(task.id)
      tasks.value = tasks.value.filter((item) => item.id !== task.id)
      ElMessage.success('任务已删除')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '删除任务失败')
    }
  }

  /** 立即执行，返回报告文本（供抽屉弹窗展示）。 */
  async function run(task: ScheduledTask): Promise<{ ok: boolean; report: string; name: string }> {
    runningId.value = task.id
    try {
      const updated = await runTask(task.id)
      replace(updated)
      if (updated.last_status === 'success') {
        ElMessage.success('任务执行完成')
        return { ok: true, report: updated.last_report || '任务已完成，但未返回报告内容。', name: task.name }
      }
      ElMessage.error(updated.last_error || '任务执行失败')
      return { ok: false, report: '', name: task.name }
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '执行任务失败')
      return { ok: false, report: '', name: task.name }
    } finally {
      runningId.value = ''
    }
  }

  return {
    tasks,
    loading,
    saving,
    runningId,
    loaded,
    activeCount,
    load,
    create,
    update,
    toggle,
    remove,
    run,
  }
})
