<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh, Search } from '@element-plus/icons-vue'

import type { SkillItem } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useSkillsStore } from '@/stores/skills'

const store = useSkillsStore()
const authStore = useAuthStore()
/** 技能属于全局配置：普通用户只能查看，启停/删除/重载仅管理员可用 */
const canManage = computed(() => authStore.isAdmin || !authStore.authEnabled)
const keyword = ref('')
const statusFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const detailVisible = ref(false)
const detail = ref<SkillItem | null>(null)

const filteredSkills = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return store.skills.filter((skill) => {
    const matchKeyword =
      !kw ||
      skill.title.toLowerCase().includes(kw) ||
      skill.name.toLowerCase().includes(kw) ||
      skill.keywords.some((word) => word.toLowerCase().includes(kw))
    const matchStatus =
      statusFilter.value === 'all' ||
      (statusFilter.value === 'enabled' ? skill.enabled : !skill.enabled)
    return matchKeyword && matchStatus
  })
})

function openDetail(skill: SkillItem): void {
  detail.value = skill
  detailVisible.value = true
}

onMounted(() => {
  void store.load()
})
</script>

<template>
  <div class="settings-view" v-loading="store.loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>技能</h1>
          <p>
            共 {{ store.skills.length }} 个技能，启用 {{ store.activeCount }} 个；停用后保留定义但不参与关键词路由。
          </p>
        </div>
        <div class="page-actions">
          <el-button
            v-if="canManage"
            type="primary"
            :icon="Refresh"
            :loading="store.reloading"
            @click="store.reload"
          >
            重新加载
          </el-button>
        </div>
      </header>

      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索技能名称或关键词"
          class="list-search"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select v-model="statusFilter" class="list-filter">
          <el-option label="全部状态" value="all" />
          <el-option label="已启用" value="enabled" />
          <el-option label="已停用" value="disabled" />
        </el-select>
      </div>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head skill-head">
            <span>技能</span>
            <span>关键词</span>
            <span>优先级</span>
            <span>状态</span>
            <span>操作</span>
          </div>

          <div v-for="skill in filteredSkills" :key="skill.name" class="list-row skill-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="skill.title">
                {{ skill.title }}
                <el-tag v-if="skill.auto" size="small" effect="plain" round class="skill-auto-tag">
                  自动学习
                </el-tag>
              </div>
              <div class="list-cell-sub">{{ skill.name }} · {{ skill.source }}</div>
            </div>

            <div class="list-cell skill-keywords">
              <el-tag v-for="word in skill.keywords" :key="word" size="small" effect="plain" round>
                {{ word }}
              </el-tag>
            </div>

            <div class="list-cell list-cell-strong">{{ skill.priority }}</div>

            <div class="list-cell">
              <span class="state-badge" :class="{ off: !skill.enabled }">
                {{ skill.enabled ? '启用' : '停用' }}
              </span>
            </div>

            <div class="list-cell list-actions">
              <button class="row-action" type="button" @click="openDetail(skill)">查看指引</button>
              <button
                v-if="canManage"
                class="row-action pill"
                type="button"
                :disabled="store.savingName === skill.name"
                @click="store.toggle(skill)"
              >
                {{ skill.enabled ? '停用' : '启用' }}
              </button>
              <button
                v-if="canManage"
                class="row-action danger"
                type="button"
                :disabled="store.savingName === skill.name"
                @click="store.remove(skill)"
              >
                删除
              </button>
            </div>
          </div>

          <p v-if="!filteredSkills.length" class="list-empty">
            {{
              store.skills.length
                ? '没有匹配的技能，试试调整搜索或筛选'
                : '暂无技能。配置模型并多问几轮后，Agent 会自动把常见分析沉淀为技能；也可在回收站恢复误删的技能。'
            }}
          </p>
        </div>
      </div>
    </div>

    <el-dialog
      v-model="detailVisible"
      :title="detail?.title"
      width="640px"
      append-to-body
      destroy-on-close
      class="skill-detail-dialog"
    >
      <div v-if="detail" class="skill-detail">
        <p class="skill-desc" :title="detail.description">{{ detail.description }}</p>
        <div class="skill-keywords">
          <el-tag
            v-for="word in detail.keywords"
            :key="`${detail.name}-${word}`"
            size="small"
            effect="plain"
            round
          >
            {{ word }}
          </el-tag>
        </div>
        <pre class="skill-guidance">{{ detail.guidance }}</pre>
      </div>
    </el-dialog>
  </div>
</template>
