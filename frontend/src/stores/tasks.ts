import { computed, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { defineStore } from 'pinia'

import {
  createTask,
  deleteTask,
  emptyTaskTrash,
  getTaskTrash,
  getTasks,
  purgeTask,
  restoreTask,
  runTask,
  updateTask,
} from '@/api'
import type { ScheduledTask, ScheduledTaskPayload, TrashedTask } from '@/api/types'

/** 定时任务：侧栏与抽屉共用 */
export const useTasksStore = defineStore('tasks', () => {
  const tasks = ref<ScheduledTask[]>([])
  const loading = ref(false)
  const saving = ref(false)
  const runningId = ref('')
  const loaded = ref(false)
  const trash = ref<TrashedTask[]>([])
  const trashLoading = ref(false)

  const activeCount = computed(() => tasks.value.filter((item) => item.enabled).length)
  const trashCount = computed(() => trash.value.length)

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

  async function update(task: ScheduledTask): Promise<boolean> {
    const message = validate(payloadOf(task))
    if (message) {
      ElMessage.warning(message)
      return false
    }
    try {
      replace(await updateTask(task.id, payloadOf(task)))
      ElMessage.success('任务已保存')
      return true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '保存任务失败')
      return false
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
      await ElMessageBox.confirm(
        `删除任务「${task.name}」？将移入回收站保留 30 天，期间可恢复。`,
        '删除任务',
        {
          confirmButtonText: '移入回收站',
          cancelButtonText: '取消',
          type: 'warning',
        },
      )
    } catch {
      return
    }
    try {
      await deleteTask(task.id)
      tasks.value = tasks.value.filter((item) => item.id !== task.id)
      await loadTrash()
      ElMessage.success('任务已移入回收站')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '删除任务失败')
    }
  }

  async function loadTrash(): Promise<void> {
    trashLoading.value = true
    try {
      trash.value = (await getTaskTrash()).items
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '任务回收站加载失败')
    } finally {
      trashLoading.value = false
    }
  }

  async function restoreFromTrash(task: TrashedTask): Promise<void> {
    try {
      const restored = await restoreTask(task.id)
      trash.value = trash.value.filter((item) => item.id !== task.id)
      tasks.value = [restored, ...tasks.value]
      ElMessage.success(`已恢复任务「${task.name}」`)
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '恢复任务失败')
    }
  }

  async function purgeFromTrash(task: TrashedTask): Promise<void> {
    try {
      await ElMessageBox.confirm(
        `彻底删除任务「${task.name}」？删除后不可恢复。`,
        '彻底删除',
        { confirmButtonText: '彻底删除', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      await purgeTask(task.id)
      trash.value = trash.value.filter((item) => item.id !== task.id)
      ElMessage.success('已彻底删除')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '彻底删除失败')
    }
  }

  async function emptyTrash(): Promise<void> {
    if (!trash.value.length) return
    try {
      await ElMessageBox.confirm(
        `清空回收站中的 ${trash.value.length} 个任务？清空后不可恢复。`,
        '清空任务回收站',
        { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      const count = await emptyTaskTrash()
      trash.value = []
      ElMessage.success(`已清空 ${count} 个任务`)
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '清空回收站失败')
    }
  }

  /** 立即执行，返回报告文本与失败原因（供弹窗展示）。 */
  async function run(
    task: ScheduledTask,
  ): Promise<{ ok: boolean; report: string; name: string; error: string }> {
    runningId.value = task.id
    try {
      const updated = await runTask(task.id)
      replace(updated)
      if (updated.last_status === 'success') {
        ElMessage.success('任务执行完成')
        return {
          ok: true,
          report: updated.last_report || '任务已完成，但未返回报告内容。',
          name: task.name,
          error: '',
        }
      }
      const error = updated.last_error || '任务执行失败'
      ElMessage.error(error)
      return { ok: false, report: '', name: task.name, error }
    } catch (error) {
      const message = error instanceof Error ? error.message : '执行任务失败'
      ElMessage.error(message)
      return { ok: false, report: '', name: task.name, error: message }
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
    trash,
    trashLoading,
    trashCount,
    load,
    create,
    update,
    toggle,
    remove,
    run,
    loadTrash,
    restoreFromTrash,
    purgeFromTrash,
    emptyTrash,
  }
})
