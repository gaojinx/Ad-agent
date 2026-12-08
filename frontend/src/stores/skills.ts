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

/** 技能注册表与技能回收站，供技能页、回收站与侧边栏共用 */
export const useSkillsStore = defineStore('skills', () => {
  const skills = ref<SkillItem[]>([])
  const loading = ref(false)
  const reloading = ref(false)
  const savingName = ref('')
  const loaded = ref(false)
  const trash = ref<TrashedSkill[]>([])
  const trashLoading = ref(false)
  const trashLoaded = ref(false)

  const activeCount = computed(() => skills.value.filter((item) => item.enabled).length)
  const trashCount = computed(() => trash.value.length)

  async function load(force = false): Promise<void> {
    if (loaded.value && !force) return
    loading.value = true
    try {
      skills.value = (await getSkills()).items
      loaded.value = true
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '技能加载失败')
    } finally {
      loading.value = false
    }
  }

  async function reload(): Promise<void> {
    reloading.value = true
    try {
      skills.value = (await reloadSkills()).items
      ElMessage.success('技能注册表已重新加载')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '重新加载失败')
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
        `删除技能「${skill.title}」？将移入回收站保留 30 天，期间可恢复，且不再参与关键词路由。`,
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

  async function restoreFromTrash(skill: TrashedSkill): Promise<void> {
    try {
      const restored = await restoreSkill(skill.name)
      trash.value = trash.value.filter((item) => item.name !== skill.name)
      skills.value = [restored, ...skills.value]
      ElMessage.success(`已恢复技能「${skill.title}」`)
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '恢复技能失败')
    }
  }

  async function purgeFromTrash(skill: TrashedSkill): Promise<void> {
    try {
      await ElMessageBox.confirm(
        `彻底删除技能「${skill.title}」？删除后不可恢复。`,
        '彻底删除',
        { confirmButtonText: '彻底删除', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      await purgeSkill(skill.name)
      trash.value = trash.value.filter((item) => item.name !== skill.name)
      ElMessage.success('已彻底删除')
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '彻底删除失败')
    }
  }

  async function emptyTrash(): Promise<void> {
    if (!trash.value.length) return
    try {
      await ElMessageBox.confirm(
        `清空技能回收站中的 ${trash.value.length} 个技能？清空后不可恢复。`,
        '清空技能回收站',
        { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      const count = await emptySkillTrash()
      trash.value = []
      ElMessage.success(`已清空 ${count} 个技能`)
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '清空技能回收站失败')
    }
  }

  return {
    skills,
    loading,
    reloading,
    savingName,
    loaded,
    trash,
    trashLoading,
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
