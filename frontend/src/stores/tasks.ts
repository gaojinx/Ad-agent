import { computed, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { defineStore } from 'pinia'

import {
  createTask,
  createTaskScript,
  deleteTask,
  emptyTaskTrash,
  fixTaskWithAi,
  getTaskTrash,
  getTasks,
  purgeTask,
  restoreTask,
  runTask,
  setTaskMode,
  updateTask,
} from '@/api'
import type { ScheduledTask, ScheduledTaskPayload, TaskFixResult, TrashedTask } from '@/api/types'

/** 定时任务：侧栏与抽屉共用 */
export const useTasksStore = defineStore('tasks', () => {
  const tasks = ref<ScheduledTask[]>([])
  const loading = ref(false)
  const saving = ref(false)
  const runningId = ref('')
  const retryingAll = ref(false)
  const fixingId = ref('')
  const togglingId = ref('')
  const scriptingId = ref('')
  const modeBusy = ref('')
  const loaded = ref(false)
  const loadError = ref('')
  const trash = ref<TrashedTask[]>([])
  const trashLoading = ref(false)
  const trashBusy = ref('')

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
      weekday: task.weekday ?? 0,
      time: task.time,
      enabled: task.enabled,
      // 带上同步配置：省略时后端按默认值处理会清掉 sync 并把 sync 任务降级为 smart
      sync: task.sync ?? null,
    }
  }

  function replace(task: ScheduledTask): void {
    const index = tasks.value.findIndex((item) => item.id === task.id)
    if (index >= 0) tasks.value[index] = task
  }

  async function load(): Promise<void> {
    loading.value = true
    loadError.value = ''
    try {
      tasks.value = (await getTasks()).items
      loaded.value = true
    } catch (error) {
      const message = error instanceof Error ? error.message : '定时任务加载失败'
      loadError.value = message
    } finally {
      loading.value = false
    }
  }

  /** 顶栏任务中心静默刷新：不打断当前页面、不弹错误提示，返回是否成功。 */
  async function refreshQuiet(): Promise<boolean> {
    try {
      tasks.value = (await getTasks()).items
      loaded.value = true
      loadError.value = ''
      return true
    } catch {
      return false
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
      const created = await createTask({ ...draft })
      if (created.duplicate) {
        // 后端按同名同频去重返回了已有任务：按 id 去重放入列表，并如实提示
        if (!tasks.value.some((item) => item.id === created.id)) {
          tasks.value = [created, ...tasks.value]
        }
        loaded.value = true
        ElMessage.info('同名同频任务已存在，已复用该任务')
        return true
      }
      tasks.value = [created, ...tasks.value]
      loaded.value = true
      loadError.value = ''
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

  /** 对话脚本化完成后，任务页重新拉取草稿，避免只看到旧列表。 */
  async function refreshTask(id: string): Promise<ScheduledTask | null> {
    try {
      const items = (await getTasks()).items
      tasks.value = items
      return items.find((item) => item.id === id) ?? null
    } catch {
      return null
    }
  }

  async function generateScript(task: ScheduledTask): Promise<ScheduledTask | null> {
    if (scriptingId.value) return null
    scriptingId.value = task.id
    try {
      const updated = await createTaskScript(task.id)
      replace(updated)
      ElMessage.success('脚本草稿已生成，请核对 SQL 后切换通道')
      return updated
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '脚本生成失败')
      return null
    } finally {
      scriptingId.value = ''
    }
  }

  async function changeMode(
    task: ScheduledTask,
    mode: 'smart' | 'script' | 'sync',
  ): Promise<ScheduledTask | null> {
    if (modeBusy.value) return null
    modeBusy.value = task.id
    try {
      const updated = await setTaskMode(task.id, mode)
      replace(updated)
      const label = mode === 'script' ? '已切换为脚本通道' : mode === 'sync' ? '已切换为数据同步' : '已切回智能模式'
      ElMessage.success(label)
      return updated
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '切换执行通道失败')
      return null
    } finally {
      modeBusy.value = ''
    }
  }

  async function toggle(task: ScheduledTask): Promise<void> {    if (togglingId.value) return
    togglingId.value = task.id
    try {
      const updated = await updateTask(task.id, {
        ...payloadOf(task),
        enabled: !task.enabled,
      })
      replace(updated)
      ElMessage.success(updated.enabled ? '任务已启用' : '任务已停用')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '切换任务状态失败')
    } finally {
      togglingId.value = ''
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

  async function restoreFromTrash(
    task: TrashedTask,
    options: { silent?: boolean } = {},
  ): Promise<boolean> {
    if (trashBusy.value) return false
    trashBusy.value = task.id
    try {
      const restored = await restoreTask(task.id)
      trash.value = trash.value.filter((item) => item.id !== task.id)
      tasks.value = [restored, ...tasks.value]
      if (!options.silent) ElMessage.success(`已恢复任务「${task.name}」`)
      return true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '恢复任务失败')
      return false
    } finally {
      trashBusy.value = ''
    }
  }

  async function purgeFromTrash(
    task: TrashedTask,
    options: { confirm?: boolean; silent?: boolean } = {},
  ): Promise<boolean> {
    const { confirm = true, silent = false } = options
    if (trashBusy.value) return false
    if (confirm) {
      try {
        await ElMessageBox.confirm(
          `彻底删除任务「${task.name}」？删除后不可恢复。`,
          '彻底删除',
          { confirmButtonText: '彻底删除', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return false
      }
    }
    trashBusy.value = task.id
    try {
      await purgeTask(task.id)
      trash.value = trash.value.filter((item) => item.id !== task.id)
      if (!silent) ElMessage.success('已彻底删除')
      return true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '彻底删除失败')
      return false
    } finally {
      trashBusy.value = ''
    }
  }

  async function emptyTrash(
    options: { confirm?: boolean; silent?: boolean } = {},
  ): Promise<number> {
    const { confirm = true, silent = false } = options
    if (!trash.value.length || trashBusy.value) return 0
    if (confirm) {
      try {
        await ElMessageBox.confirm(
          `清空回收站中的 ${trash.value.length} 个任务？清空后不可恢复。`,
          '清空任务回收站',
          { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return 0
      }
    }
    trashBusy.value = '__all__'
    try {
      const count = await emptyTaskTrash()
      trash.value = []
      if (!silent) ElMessage.success(`已清空 ${count} 个任务`)
      return count
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '清空回收站失败')
      return 0
    } finally {
      trashBusy.value = ''
    }
  }

  /** 立即执行，返回报告文本、最新任务与失败原因；可传区间对同步任务手动补数。 */
  async function run(
    task: ScheduledTask,
    options?: { date_start?: string; date_end?: string; silent?: boolean },
  ): Promise<{ ok: boolean; report: string; name: string; error: string; task: ScheduledTask }> {
    runningId.value = task.id
    try {
      const range =
        options?.date_start && options?.date_end
          ? { date_start: options.date_start, date_end: options.date_end }
          : undefined
      const updated = await runTask(task.id, range)
      replace(updated)
      if (updated.last_status === 'success') {
        if (!options?.silent) ElMessage.success('任务执行完成')
        return {
          ok: true,
          report: updated.last_report || '任务已完成，但未返回报告内容。',
          name: task.name,
          error: '',
          task: updated,
        }
      }
      const error = updated.last_error || '任务执行失败'
      if (!options?.silent) ElMessage.error(error)
      return { ok: false, report: '', name: task.name, error, task: updated }
    } catch (error) {
      const message = error instanceof Error ? error.message : '执行任务失败'
      if (!options?.silent) ElMessage.error(message)
      return { ok: false, report: '', name: task.name, error: message, task }
    } finally {
      runningId.value = ''
    }
  }

  /** 一键重试全部失败任务：串行执行，避免同时占满后端与模型调用。 */
  async function runFailed(
    failedTasks: ScheduledTask[],
  ): Promise<{ total: number; ok: number; failed: number }> {
    const total = failedTasks.length
    if (!total || retryingAll.value || runningId.value) return { total: 0, ok: 0, failed: 0 }
    retryingAll.value = true
    let ok = 0
    let failed = 0
    try {
      for (const task of failedTasks) {
        const result = await run(task, { silent: true })
        if (result.ok) ok += 1
        else failed += 1
      }
    } finally {
      retryingAll.value = false
      runningId.value = ''
    }
    if (ok && !failed) ElMessage.success(`已重试 ${ok} 个失败任务，全部成功`)
    else if (ok) ElMessage.warning(`重试完成：${ok} 个成功，${failed} 个仍失败`)
    else ElMessage.error(`已重试 ${failed} 个失败任务，仍然失败`)
    return { total, ok, failed }
  }

  /** AI 读取任务报错并执行安全修复，返回诊断结果与最新任务。 */
  async function fixWithAi(task: ScheduledTask): Promise<TaskFixResult | null> {
    if (fixingId.value) return null
    fixingId.value = task.id
    try {
      const result = await fixTaskWithAi(task.id)
      replace(result.task)
      return result
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : 'AI 修复失败，请稍后重试')
      return null
    } finally {
      if (fixingId.value === task.id) fixingId.value = ''
    }
  }

  return {
    tasks,
    loading,
    saving,
    runningId,
    retryingAll,
    fixingId,
    togglingId,
    scriptingId,
    modeBusy,
    loaded,
    loadError,
    activeCount,
    trash,
    trashLoading,
    trashBusy,
    trashCount,
    load,
    refreshQuiet,
    create,
    update,
    refreshTask,
    generateScript,
    changeMode,
    toggle,
    remove,
    run,
    runFailed,
    fixWithAi,
    loadTrash,
    restoreFromTrash,
    purgeFromTrash,
    emptyTrash,
  }
})
