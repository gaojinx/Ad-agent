import { computed, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { defineStore } from 'pinia'

import {
  emptySkillTrash,
  getSkills,
  getSkillTrash,
  purgeSkill,
  reloadSkills,
  restoreSkill,
  trashSkill,
  updateSkill,
} from '@/api'
import type { SkillItem, TrashedSkill } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import { usePreferencesStore } from '@/stores/preferences'

/** 已知自动技能名单：新出现的推送到通知中心；首次访问只记录不打扰（随账号入库） */
function notifyAutoLearned(items: SkillItem[]): void {
  const autoItems = items.filter((item) => item.auto)
  if (!autoItems.length) return
  const preferences = usePreferencesStore()
  const stored = preferences.prefs.known_auto_skills
  const known = Array.isArray(stored) ? stored : null
  if (known) {
    const fresh = autoItems.filter((item) => !known.includes(item.name))
    if (fresh.length) {
      const chatStore = useChatStore()
      for (const skill of fresh.slice(0, 3)) {
        chatStore.pushNotice(
          'skill',
          `自动学习了新技能「${skill.title}」`,
          skill.description || '来自近期对话的沉淀，可在技能页查看或停用',
        )
      }
    }
  }
  const next = autoItems.map((item) => item.name).slice(0, 200)
  if (!known || JSON.stringify(next) !== JSON.stringify(known)) {
    preferences.set({ known_auto_skills: next })
  }
}

/** 技能注册表与技能回收站，供技能页、回收站与侧边栏共用 */
export const useSkillsStore = defineStore('skills', () => {
  const skills = ref<SkillItem[]>([])
  const loading = ref(false)
  const reloading = ref(false)
  const savingName = ref('')
  const loaded = ref(false)
  const loadError = ref('')
  const trash = ref<TrashedSkill[]>([])
  const trashLoading = ref(false)
  const trashLoaded = ref(false)
  const trashBusy = ref('')

  const activeCount = computed(() => skills.value.filter((item) => item.enabled).length)
  const trashCount = computed(() => trash.value.length)

  async function load(force = false): Promise<void> {
    if (loaded.value && !force) return
    loading.value = true
    loadError.value = ''
    try {
      const items = (await getSkills()).items
      skills.value = items
      loaded.value = true
      loadError.value = ''
      notifyAutoLearned(items)
    } catch (error) {
      const message = error instanceof Error ? error.message : '技能加载失败'
      loadError.value = message
    } finally {
      loading.value = false
    }
  }

  async function reload(): Promise<void> {
    reloading.value = true
    try {
      const items = (await reloadSkills()).items
      skills.value = items
      loaded.value = true
      loadError.value = ''
      notifyAutoLearned(items)
      ElMessage.success('技能注册表已重新加载')
    } catch (error) {
      const message = error instanceof Error ? error.message : '重新加载失败'
      loadError.value = message
      ElMessage.error(message)
    } finally {
      reloading.value = false
    }
  }

  async function toggle(skill: SkillItem): Promise<void> {
    savingName.value = skill.name
    try {
      skills.value = (await updateSkill(skill.name, !skill.enabled)).items
      ElMessage.success(skill.enabled ? `已停用「${skill.title}」` : `已启用「${skill.title}」`)
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '技能状态更新失败')
    } finally {
      savingName.value = ''
    }
  }

  async function remove(skill: SkillItem): Promise<void> {
    try {
      await ElMessageBox.confirm(
        `删除技能「${skill.title}」？将移入回收站保留 30 天，期间可恢复。`,
        '删除技能',
        { type: 'warning', confirmButtonText: '移入回收站', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    try {
      skills.value = (await trashSkill(skill.name)).items
      await loadTrash(true)
      ElMessage.success('技能已移入回收站')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '删除技能失败')
    }
  }

  async function loadTrash(force = false): Promise<void> {
    if (trashLoaded.value && !force) return
    trashLoading.value = true
    try {
      trash.value = (await getSkillTrash()).items
      trashLoaded.value = true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '技能回收站加载失败')
    } finally {
      trashLoading.value = false
    }
  }

  async function restoreFromTrash(
    skill: TrashedSkill,
    options: { silent?: boolean } = {},
  ): Promise<boolean> {
    if (trashBusy.value) return false
    trashBusy.value = skill.name
    try {
      const restored = await restoreSkill(skill.name)
      trash.value = trash.value.filter((item) => item.name !== skill.name)
      skills.value = [restored, ...skills.value]
      if (!options.silent) ElMessage.success(`已恢复技能「${skill.title}」`)
      return true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '恢复技能失败')
      return false
    } finally {
      trashBusy.value = ''
    }
  }

  async function purgeFromTrash(
    skill: TrashedSkill,
    options: { confirm?: boolean; silent?: boolean } = {},
  ): Promise<boolean> {
    const { confirm = true, silent = false } = options
    if (trashBusy.value) return false
    if (confirm) {
      try {
        await ElMessageBox.confirm(
          `彻底删除技能「${skill.title}」？删除后不可恢复。`,
          '彻底删除',
          { confirmButtonText: '彻底删除', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return false
      }
    }
    trashBusy.value = skill.name
    try {
      await purgeSkill(skill.name)
      trash.value = trash.value.filter((item) => item.name !== skill.name)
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
          `清空技能回收站中的 ${trash.value.length} 个技能？清空后不可恢复。`,
          '清空技能回收站',
          { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return 0
      }
    }
    trashBusy.value = '__all__'
    try {
      const count = await emptySkillTrash()
      trash.value = []
      if (!silent) ElMessage.success(`已清空 ${count} 个技能`)
      return count
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '清空技能回收站失败')
      return 0
    } finally {
      trashBusy.value = ''
    }
  }

  return {
    skills,
    loading,
    reloading,
    savingName,
    loaded,
    loadError,
    trash,
    trashLoading,
    trashBusy,
    trashCount,
    activeCount,
    load,
    reload,
    toggle,
    remove,
    loadTrash,
    restoreFromTrash,
    purgeFromTrash,
    emptyTrash,
  }
})
